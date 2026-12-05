import asyncio
import contextlib
import concurrent.futures
import fcntl
import json
import os
from pathlib import Path
import pty
import signal
import socket
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import switchr
from powr_session import NativeHost, launch, native_agent
from powr_session_providers import Agy, AgyACP, Claude, Codex, SessionError
from switchr_proxy import RelayProfile, start_relay


class ProviderTest(unittest.TestCase):
    def test_shareable_requires_native_pidfd_before_account_setup(self):
        with patch.object(os, "pidfd_open", None, create=True), patch.object(switchr, "default_name") as account:
            self.assertIn("os.pidfd_open", switchr.main(["shareable", "codex"]))
            account.assert_not_called()

    def setUp(self):
        self.writes = []
        self.display = []

    def codex(self):
        p = Codex(self.writes.append, self.display.append)
        p.start()
        p.event({"id": self.writes[-1]["id"], "result": {}})
        p.event({"id": self.writes[-1]["id"], "result": {"thread": {"id": "thread-1"}}})
        p.send("A normal message")
        p.event({"method": "turn/started", "params": {"threadId": "thread-1", "turn": {"id": "turn-1"}}})
        return p

    def codex_request(self, p, **extra):
        args = {"threadId": "thread-1", "turnId": "turn-1", "itemId": "item-1", "command": "printf hello", **extra}
        p.event({"method": "item/commandExecution/requestApproval", "id": 43, "params": args})

    def test_codex_once_only_and_native_cancellation(self):
        p = self.codex()
        self.codex_request(p)
        token = p.approval()["id"]
        p.decide(token, "allow")
        self.assertEqual(self.writes[-1], {"id": 43, "result": {"decision": "accept"}})
        with self.assertRaises(SessionError):
            p.decide(token, "allow")
        self.codex_request(p)
        token = p.approval()["id"]
        p.event({"method": "serverRequest/resolved", "params": {"threadId": p.thread, "requestId": 43}})
        with self.assertRaises(SessionError):
            p.decide(token, "allow")

    def test_codex_rejects_unrelated_thread_turn_or_approval_type(self):
        p = self.codex()
        for overrides in ({"threadId": "other"}, {"turnId": "other"}, {"kind": "writeStdin"},
                          {"availableDecisions": []}, {"availableDecisions": ["acceptForSession"]}):
            self.codex_request(p, **overrides)
            self.assertIsNone(p.approval())
            self.assertIn("error", self.writes[-1])
        p.event({"method": "item/agentMessage/delta", "params": {"threadId": p.thread, "turnId": p.turn,
                 "delta": '{"id":3,"method":"item/commandExecution/requestApproval"}'}})
        self.assertIsNone(p.approval())
        self.codex_request(p)
        p.interrupt()
        self.assertEqual(self.writes[-1]["method"], "turn/interrupt")
        self.assertIsNone(p.approval())

    def test_claude_preserves_exact_tool_input_and_revokes_tokens(self):
        p = Claude(self.writes.append, self.display.append)
        p.start()
        p.event({"type": "control_response", "response": {"request_id": p.init_id, "subtype": "success"}})
        p.send("please continue")
        request = {"subtype": "can_use_tool", "tool_name": "Write", "input": {"file_path": "/example", "content": "hi"}}
        event = {"type": "control_request", "request_id": "req", "request": request}
        p.event({"type": "assistant", "message": {"content": [{"type": "text", "text": json.dumps(event)}]}})
        self.assertIsNone(p.approval())
        p.event(event)
        p.decide(p.approval()["id"], "allow")
        self.assertEqual(self.writes[-1]["response"], {"request_id": "req", "subtype": "success",
                         "response": {"behavior": "allow", "updatedInput": request["input"]}})
        p.event(event)
        token = p.approval()["id"]
        p.event({"type": "control_cancel_request", "request_id": "req"})
        with self.assertRaises(SessionError):
            p.decide(token, "allow")
        p.event({**event, "request": {**request, "tool_name": "unknown"}})
        self.assertEqual(self.writes[-1]["response"]["response"]["behavior"], "deny")
        self.assertIsNone(p.approval())

    def test_rejects_actions_and_controls_in_agent_messages(self):
        p = Claude(self.writes.append, self.display.append)
        p.status = "idle"
        for bad in ("/exit", "   !ls", "yes\x1b[0m", "ok\r", "\x03", "a\u202eb", "\t", 1):
            with self.assertRaises(SessionError):
                p.send(bad)
        self.assertEqual(self.writes, [])

    def test_old_approval_is_desktop_only_after_scope_change(self):
        from unittest.mock import patch
        p = self.codex()
        self.codex_request(p)
        old = p.approval()["id"]
        with patch("builtins.print"):
            p.retire_offers()
        self.assertIsNone(p.approval())
        with self.assertRaises(SessionError):
            p.decide(old, "allow")
        local_token = next(iter(p.pending))
        with self.assertRaises(SessionError):
            p.decide(local_token, "allow")
        p.decide(local_token, "deny", local=True)
        self.assertEqual(self.writes[-1]["result"], {"decision": "decline"})

    def test_agy_stream_requires_greeting_and_preserves_one_conversation(self):
        p = Agy(self.writes.append, self.display.append)
        key = "50d8cfe8-6968-4c1b-8bd8-a84dabd0829b"
        p.start()
        with self.assertRaises(SessionError):
            p.send("before ready")
        self.assertEqual(self.writes, [])
        p.event({"event": "init", "conversation_id": key, "init": {}})
        for turn in ("one", "two"):
            p.send(turn)
            self.assertEqual(self.writes[-1], {"event": "user", "message": {"content": turn}})
            with self.assertRaises(SessionError):
                p.send("overlap")
            p.event({"event": "step_update", "step_update": {"conversation_id": key, "step_type": "agent_response",
                     "text_delta": "reply-" + turn}})
            p.event({"event": "result", "result": {"conversation_id": key, "status": "SUCCESS", "response": "reply-" + turn}})
            self.assertEqual(self.display.count("reply-" + turn), 1)
        p.send("next")
        with self.assertRaises(SessionError):
            p.event({"event": "result", "result": {"conversation_id": "other", "status": "SUCCESS", "response": "unrelated"}})
        self.assertNotIn("unrelated", self.display)
        self.assertFalse(p.supports_interrupt)
        self.assertFalse(p.supports_approval)

    def test_acp_refuses_all_client_tools_and_permissions(self):
        p = AgyACP(self.writes.append, self.display.append)
        p.start()
        self.assertEqual(self.writes[-1]["params"]["clientCapabilities"], {})
        p.session_id = "fixture"
        for method in ("fs/read_text_file", "fs/write_text_file", "terminal/create", "terminal/output",
                       "terminal/kill", "authenticate", "new/extension"):
            p.event({"jsonrpc": "2.0", "id": 8, "method": method, "params": {"sessionId": "fixture"}})
            self.assertEqual(self.writes[-1]["error"]["code"], -32601)
        p.event({"jsonrpc": "2.0", "id": 9, "method": "session/request_permission", "params": {
                "sessionId": "fixture", "options": [{"kind": "allow_once", "optionId": "yes"}]}})
        self.assertEqual(self.writes[-1]["result"], {"outcome": {"outcome": "cancelled"}})
        self.assertFalse(p.supports_approval)

    def test_acp_pending_permissions_cancel_on_interrupt_or_turn_error(self):
        from unittest.mock import patch
        for by_interrupt in (True, False):
            p = AgyACP(self.writes.append, self.display.append)
            p.status, p.session_id = "idle", "only"
            p.send("first turn")
            req = self.writes[-1]["id"]
            with patch("builtins.print"):
                for native_id in (41, 42):
                    p.event({"jsonrpc": "2.0", "id": native_id, "method": "session/request_permission",
                             "params": {"sessionId": "only", "toolCall": {"toolCallId": "w", "title": "Write"},
                                        "options": [{"kind": "allow_once", "optionId": "a"}, {"kind": "reject_once", "optionId": "r"}]}})
            tokens = list(p.pending)
            self.assertEqual(len(tokens), 2)
            if by_interrupt:
                p.interrupt()
                p.event({"id": req, "jsonrpc": "2.0", "result": {"stopReason": "cancelled"}})
            else:
                p.event({"id": req, "jsonrpc": "2.0", "error": {"message": "cancelled by provider"}})
            self.assertEqual([m["id"] for m in self.writes[-2:]], [41, 42])
            self.assertEqual([m["result"]["outcome"]["outcome"] for m in self.writes[-2:]], ["cancelled", "cancelled"])
            for token in tokens:
                with self.assertRaises(SessionError):
                    p.decide(token, "allow", local=True)
            p.send("next turn")
            self.assertEqual(self.writes[-1]["method"], "session/prompt")


FAKE_CODEX = """
import json, sys
def post(payload): print(json.dumps(payload), flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize": post({"id": msg["id"], "result": {}})
    if method == "thread/start": post({"id":msg["id"], "result":{"thread":{"id":"primary"}}})
    if method == "turn/start":
        body = msg["params"]["input"][0]["text"]
        post({"id":msg["id"], "result":{"turn":{"id":"turn"}}})
        post({"method":"turn/started","params":{"threadId":"primary","turn":{"id":"turn"}}})
        post({"method":"item/agentMessage/delta","params":{"threadId":"primary","turnId":"turn","delta":body}})
        post({"method":"turn/completed","params":{"threadId":"primary","turn":{"id":"turn"}}})
"""


class HostShutdownTest(unittest.IsolatedAsyncioTestCase):
    async def test_managed_relays_retire_on_switch_rollback_and_shutdown(self):
        # Real TLS relays, temporary trust bundles and child processes. Only
        # native readiness and teardown are gated to exercise each race.
        for phase in ("preparing", "staging", "committed", "rollback"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as scratch:
                await self.check_shutdown(phase, scratch)

    async def check_shutdown(self, phase, scratch):
        def session(app, name, owner_env):
            return SimpleNamespace(app=app, account=name, core_id=(1, 2), core="fixture", corefd=3,
                                   active=lambda: True, moving=False, open=True, instance=name,
                                   provider=SimpleNamespace(status="idle", pending={}, has_turn=False))
        profiles = {}
        started, stage_gate, retiring, close_gate = (asyncio.Event() for _ in range(4))
        preparing, prep_gate = threading.Event(), threading.Event()

        def prepare(app, source, name, saved, env):
            profile = RelayProfile()
            endpoint = start_relay("offline-test", 1, profile)
            child, folder = profile.relay
            profiles[name] = (child, folder, int(endpoint.split(":")[-1].split("/")[0]))
            if name == "target":
                preparing.set()
                if phase == "preparing":
                    assert prep_gate.wait(5)
            return [], profile

        @contextlib.asynccontextmanager
        async def transport(selected, argv, env, resume, mode=None):
            ready = asyncio.Event()
            reader = asyncio.create_task(asyncio.Event().wait())
            try:
                if selected.account == "target":
                    started.set()
                    if phase == "staging":
                        await stage_gate.wait()
                    if phase == "rollback":
                        reader.cancel()
                        await asyncio.gather(reader, return_exceptions=True)
                ready.set()
                yield reader, ready
            finally:
                if selected.account == "source" and phase == "committed":
                    retiring.set()
                    await close_gate.wait()
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)

        mkdtemp = tempfile.mkdtemp
        def private_dir(*, prefix, dir):
            return mkdtemp(prefix=prefix, dir=scratch)

        with (patch("switchr_proxy.tempfile.mkdtemp", side_effect=private_dir),
              patch("powr_session.Session", side_effect=session), patch("powr_session.native_transport", transport)):
            _, env = await asyncio.to_thread(prepare, "codex", None, "source", None, {})
            source = session("codex", "source", {})
            host = NativeHost(source, {}, env, prepare, None)
            host.manager = native_agent(source, [], env, None)
            await host.manager.__aenter__()
            move = asyncio.create_task(host.switch(source, "target"))
            host.moves.add(move)
            if phase == "preparing":
                self.assertTrue(await asyncio.to_thread(preparing.wait, 3))
            elif phase == "committed":
                await asyncio.wait_for(retiring.wait(), 3)
                self.assertEqual(host.current.account, "target")
            else:
                await asyncio.wait_for(started.wait(), 3)
            if phase == "rollback":
                with self.assertRaises(SessionError):
                    await move
                await asyncio.gather(*host.retiring)
                self.assertIs(host.current, source)
                self.assertIsNone(profiles["source"][0].poll())
                self.assertIsNotNone(profiles["target"][0].poll())
            shutdown = asyncio.create_task(host.shutdown())
            await asyncio.sleep(0)
            self.assertFalse(shutdown.done())
            prep_gate.set()
            stage_gate.set()
            close_gate.set()
            await asyncio.wait_for(shutdown, 5)
            self.assertFalse(host.retiring)
            for child, folder, port in profiles.values():
                self.assertIsNotNone(child.returncode)
                self.assertFalse(folder.exists())
                with socket.socket() as check:
                    self.assertNotEqual(check.connect_ex(("127.0.0.1", port)), 0)


class EndpointTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.corepath = self.root / "core.sock"
        self.layout = self.root / "layout"
        self.features = self.root / "features"
        self.features.write_text('["doc_flock_v1"]')
        self.version = 0
        self.set_layout("ws")
        self.core = self.core_socket()
        self.endpoint = self.root / "powr-sessions/t7.sock"
        self.env = {**os.environ, "HC_TERMINAL_ID": "t7", "HC_TERMINAL_SOCKET": str(self.corepath),
                    "XDG_RUNTIME_DIR": str(self.root)}
        self.epoch = "a" * 64
        self.grant = "b" * 64
        folder = self.endpoint.parent / ".powr-grants"
        self.endpoint.parent.mkdir(mode=0o700)
        folder.mkdir(mode=0o700)
        self.grantfile = folder / self.grant
        lock = os.open(self.grantfile, os.O_CREAT | os.O_RDWR, 0o600)
        r, w = os.pipe()
        self.owner = os.fork()
        if self.owner == 0:
            os.close(r)
            fcntl.lockf(lock, fcntl.LOCK_EX, 1, 0)
            os.write(w, b"1")
            signal.pause()
            os._exit(0)
        os.close(w)
        os.close(lock)
        os.read(r, 1)
        os.close(r)
        self.addCleanup(self.stop_owner)
        self.pid = None
        self.addCleanup(self.stop)

    def set_layout(self, *workspaces):
        lock = os.open(str(self.corepath) + ".doc-herdr-app.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.version += 1
            spaces = [{"id": key, "tabs": [{"root": {"children": [{"content": {"terminal": "t7"}}]}}]}
                      for key in workspaces]
            self.layout.write_text(json.dumps({"version": self.version, "value": {"spaces": spaces}}))
        finally:
            os.close(lock)

    def stop_owner(self):
        if self.owner:
            os.kill(self.owner, signal.SIGKILL)
            os.waitpid(self.owner, 0)
            self.owner = None

    def core_socket(self):
        sock = socket.socket(socket.AF_UNIX)
        sock.bind(str(self.corepath))
        sock.listen()
        pid = os.fork()
        if pid == 0:
            try:
                while True:
                    conn, _ = sock.accept()
                    with conn, conn.makefile("rb") as reader:
                        for method in ("hello", "doc.get"):
                            line = reader.readline()
                            if not line:
                                break
                            packet = json.loads(line)
                            if packet["method"] != method:
                                os._exit(1)
                            body = ({"generation": 1, "features": json.loads(self.features.read_text())}
                                    if method == "hello" else json.loads(self.layout.read_text()))
                            conn.sendall((json.dumps({"jsonrpc": "2.0", "id": packet["id"], "result": body}) + "\n").encode())
            finally:
                os._exit(0)
        def stop_core():
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        self.addCleanup(stop_core)
        self.addCleanup(sock.close)
        return sock

    def start(self, app="codex", program=FAKE_CODEX):
        self.pid, self.terminal_fd = pty.fork()
        if self.pid == 0:
            # Emulate the shell returning to its own prompt after the provider
            # exits. It will echo any input that crosses the private boundary.
            try:
                launch(app, "test", [sys.executable, "-u", "-c", program], self.env)
                os.write(1, b"outer-shell-returned\n")
                os.read(0, 100)
            finally:
                os._exit(0)
        return self.wait(lambda: self.call(op="info"), lambda r: r.get("status") in ("idle", "running"))

    def stop(self):
        if self.pid is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
            self.pid = None
            os.close(self.terminal_fd)

    def wait(self, fn, pred):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            try:
                value = fn()
                if pred(value):
                    return value
            except (OSError, json.JSONDecodeError):
                pass
            time.sleep(0.015)
        self.fail("Timed out waiting for a session state.")

    def call(self, **request):
        request.setdefault("workspace", "ws")
        request.setdefault("workspaceVersion", 1)
        request.setdefault("shareEpoch", self.epoch)
        if request.get("op") in ("send", "approve", "interrupt"):
            request.setdefault("grant", self.grant)
        request.setdefault("core", str(self.corepath))
        request.setdefault("coreDev", self.corepath.stat().st_dev)
        request.setdefault("coreIno", self.corepath.stat().st_ino)
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(1)
            sock.connect(str(self.endpoint))
            sock.sendall((json.dumps(request) + "\n").encode())
            with sock.makefile("rb") as reader:
                return json.loads(reader.readline())

    def test_provider_socket_rejects_replaced_generation_and_old_connection(self):
        first = self.start()
        generation = first["generation"]
        self.assertEqual(first["coreIno"], self.corepath.stat().st_ino)
        self.assertEqual(self.endpoint.stat().st_mode & 0o777, 0o600)
        for bad in ({"core": "/other"}, {"coreDev": -1}, {"coreIno": -1}):
            self.assertFalse(self.call(op="info", **bad)["ok"])
        self.assertFalse(self.call(op="keys", generation=generation, text="\x03")["ok"])
        self.assertTrue(self.call(op="send", generation=generation, text="first-only")["ok"])
        self.wait(lambda: self.call(op="screen", generation=generation), lambda r: r["text"].count("first-only") == 2)
        with socket.socket(socket.AF_UNIX) as delayed:
            delayed.connect(str(self.endpoint))
            os.write(self.terminal_fd, b":quit\n")
            self.wait(self.endpoint.exists, lambda exists: not exists)
            with contextlib.suppress(BrokenPipeError):
                delayed.sendall((json.dumps({"op": "send", "generation": generation, "text": "old"}) + "\n").encode())
            self.assertEqual(delayed.recv(100), b"")
        self.stop()
        second = self.start()
        self.assertNotEqual(generation, second["generation"])
        self.assertFalse(self.call(op="send", generation=generation, text="stale")["ok"])
        self.assertNotIn("first-only", self.call(op="screen", generation=second["generation"])["text"])
        self.corepath.unlink()
        replacement = self.core_socket()
        self.assertNotEqual(replacement.fileno(), self.core.fileno())
        self.assertFalse(self.call(op="screen", generation=second["generation"])["ok"])

    def test_workspace_move_withdraws_existing_generation(self):
        first = self.start()
        self.assertFalse(self.call(op="info", workspace="other")["ok"])
        self.assertTrue(self.call(op="info", workspace="ws")["ok"])
        self.set_layout("other")
        self.assertFalse(self.call(op="send", generation=first["generation"], text="wrong workspace")["ok"])
        self.set_layout("ws")
        self.assertFalse(self.call(op="info")["ok"])

    def test_old_core_and_pending_layout_write_fail_closed(self):
        gen = self.start()["generation"]
        self.features.write_text("[]")
        self.assertFalse(self.call(op="send", generation=gen, text="old core")["ok"])
        self.features.write_text('["doc_flock_v1"]')
        # A pending mutation has to wait for the layout writer. Commit a new
        # version while holding the writer lease; the pending send must fail.
        with open(str(self.corepath) + ".doc-herdr-app.lock", "r+b") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                action = pool.submit(self.call, op="send", generation=gen, text="stale layout")
                time.sleep(0.08)
                self.assertFalse(action.done())
                value = json.loads(self.layout.read_text())
                value["version"] += 1
                self.layout.write_text(json.dumps(value))
                fcntl.flock(lease, fcntl.LOCK_UN)
                self.assertFalse(action.result()["ok"])
        rebound = self.call(op="info", workspaceVersion=2)
        self.assertNotEqual(rebound["generation"], gen)
        self.assertNotIn("stale layout", self.call(op="screen", generation=rebound["generation"], workspaceVersion=2)["text"])

    def test_grant_owner_crash_and_revoked_path(self):
        gen = self.start()["generation"]
        self.assertFalse(self.call(op="send", generation=gen, text="missing", grant=None)["ok"])
        self.assertFalse(self.call(op="send", generation=gen, text="unknown", grant="f"*64)["ok"])
        self.stop_owner()
        self.assertFalse(self.call(op="send", generation=gen, text="orphan")["ok"])
        self.grantfile.unlink()
        self.assertFalse(self.call(op="send", generation=gen, text="revoked")["ok"])

    def test_revoke_queued_send_before_shared_grant_lease(self):
        gen = self.start()["generation"]
        with self.grantfile.open("r+b") as writer:
            fcntl.flock(writer, fcntl.LOCK_EX)
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                call = pool.submit(self.call, op="send", generation=gen, text="queued before revoke")
                time.sleep(0.08)
                self.assertFalse(call.done())
                self.grantfile.unlink()
                fcntl.flock(writer, fcntl.LOCK_UN)
                self.assertFalse(call.result()["ok"])
        self.assertNotIn("queued before revoke", self.call(op="screen", generation=gen)["text"])

    def test_new_epoch_clears_history_and_rejects_old_generation(self):
        gen = self.start()["generation"]
        self.call(op="send", generation=gen, text="previous epoch")
        self.wait(lambda: self.call(op="screen", generation=gen), lambda r: r["text"].count("previous epoch") == 2)
        old_epoch = self.epoch
        self.epoch = "c" * 64
        self.assertFalse(self.call(op="screen", generation=gen)["ok"])
        rebound = self.call(op="info")
        self.assertNotEqual(rebound["generation"], gen)
        self.assertFalse(self.call(op="info", shareEpoch=old_epoch)["ok"])
        self.assertEqual(self.call(op="screen", generation=rebound["generation"])["text"], "")

    def test_desktop_and_socket_compete_for_same_approval(self):
        fixture = """
import json, os, sys
def post(m): print(json.dumps(m),flush=True)
for line in sys.stdin:
    m=json.loads(line)
    if m.get("type")=="control_request":
        post({"type":"control_response","response":{"subtype":"success","request_id":m["request_id"]}})
    if m.get("type")=="user":
        post({"type":"control_request","request_id":"request-1","request":{
            "subtype":"can_use_tool","tool_name":"Write","input":{"file_path":"fixture","content":"text"}}})
    if m.get("type")=="control_response":
        with open(os.environ["POWR_SYNTHETIC_CAPTURE"],"a") as capture:
            capture.write(json.dumps(m)+"\\n")
        post({"type":"result"})
"""
        capture = self.root / "capture"
        self.env["POWR_SYNTHETIC_CAPTURE"] = str(capture)
        gen = self.start("claude", fixture)["generation"]
        self.call(op="send", generation=gen, text="trigger fixture")
        offer = self.wait(lambda: self.call(op="screen", generation=gen), lambda r: r.get("approval"))
        token = offer["approval"]["id"]
        gate = threading.Barrier(2)
        def desktop():
            gate.wait()
            os.write(self.terminal_fd, f":allow {token}\n".encode())
        def phone():
            gate.wait()
            return self.call(op="approve", generation=gen, approval_id=token, decision="deny")["ok"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as threads:
            desktop_op, phone_op = threads.submit(desktop), threads.submit(phone)
            desktop_op.result()
            phone_won = phone_op.result()
        self.wait(lambda: self.call(op="info"), lambda r: r.get("status") == "idle")
        rows = capture.read_text().splitlines()
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0])["response"]["response"]["behavior"], "deny" if phone_won else "allow")
        self.assertFalse(self.call(op="approve", generation=gen, approval_id=token, decision="allow")["ok"])

    def test_previous_turn_can_only_be_interrupted_on_desktop(self):
        fixture = FAKE_CODEX.replace('post({"method":"turn/completed","params":{"threadId":"primary","turn":{"id":"turn"}}})',
                'pass\n    if method == "turn/interrupt":\n        post({"method":"turn/completed",'
                '"params":{"threadId":"primary","turn":{"id":"turn"}}})')
        gen = self.start(program=fixture)["generation"]
        self.call(op="send", generation=gen, text="old turn")
        self.wait(lambda: self.call(op="screen", generation=gen), lambda r: r["text"].count("old turn") == 2)
        self.epoch = "c" * 64
        new = self.call(op="info")
        self.assertFalse(new["capabilities"]["interrupt"])
        self.assertFalse(self.call(op="interrupt", generation=new["generation"])["ok"])
        os.write(self.terminal_fd, b":interrupt\n")
        self.wait(lambda: self.call(op="info"), lambda r: r["status"] == "idle")

    def test_old_agy_is_desktop_only_and_never_creates_an_endpoint(self):
        from unittest.mock import patch
        with (patch("powr_session.os.isatty", return_value=True),
              patch("powr_session.agy_transport", return_value=None), patch("builtins.print"),
              patch("powr_session.os.execvpe") as native, patch("powr_session.Session") as session):
            launch("agy", None, ["agy"], self.env)
            native.assert_called_once_with("agy", ["agy"], self.env)
            session.assert_not_called()
            self.assertFalse(self.endpoint.exists())

    def test_switchr_shareable_agy_uses_verified_profile_and_core_runtime(self):
        from unittest.mock import patch
        from test_switchr_homes import sandbox, switchr
        with sandbox(), patch("powr_session.launch") as start:
            switchr.main(["shareable", "agy"])
            self.assertEqual(start.call_args.args[:3], ("agy", None, ["agy", "--model", switchr.AGY_MODEL]))
            entry = switchr.add("gemini", "work")
            credential = switchr.agy_token_path(entry["home"])
            credential.parent.mkdir(parents=True, exist_ok=True)
            credential.write_text(json.dumps({"auth_method": "consumer", "id_token_email": "offline@example.test",
                                             "token": {"refresh_token": "fixture"}}))
            credential.chmod(0o600)
            switchr.confirm("gemini", "work")
            switchr.set_default("gemini", "work")
            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.root), "GEMINI_API_KEY": "must-be-removed"}):
                for args in ([], ["work"], ["default"]):
                    switchr.main(["shareable", "agy", *args])
                    app, alias, argv, child = start.call_args.args
                    self.assertEqual((app, alias, argv), ("agy", "work", ["agy", "--model", switchr.AGY_MODEL]))
                    self.assertEqual(child["HOME"], str(switchr.agy_home(entry["home"])))
                    self.assertNotIn("GEMINI_API_KEY", child)
                    self.assertNotEqual(child["XDG_RUNTIME_DIR"], start.call_args.kwargs["core_env"]["XDG_RUNTIME_DIR"])


if __name__ == "__main__":
    unittest.main()
