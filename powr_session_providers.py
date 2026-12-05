"""Typed, private stdio transports. Model output is always display data."""

import json
import os
import secrets
import unicodedata
import uuid


class SessionError(ValueError):
    pass


def printable(value):
    return "".join(c for c in str(value) if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Cs"))


def prompt_text(value):
    if (not isinstance(value, str) or not value.strip() or "\t" in value or printable(value) != value
            or value.lstrip().startswith(("/", "!")) or len(value.encode()) > 8192):
        raise SessionError("Enter a plain-text agent message of up to 8192 bytes.")
    return value


class Provider:
    supports_approval = True
    supports_interrupt = True

    def __init__(self, write, display):
        self.write = write
        self.display = display
        self.status = "starting"
        self.pending = {}
        self.share_turn = True
        self.has_turn = False
        self.resume_id = None

    def offer(self, native_id, details, respond, *, desktop_only=False):
        # No truncation or invisible controls in the action presented for consent.
        if any(entry[0] == native_id for entry in self.pending.values()):
            raise SessionError("Duplicate provider approval.")
        summary = json.dumps(details, ensure_ascii=True, sort_keys=True)
        if len(summary) > 8192:
            return False
        token = secrets.token_hex(24)
        self.pending[token] = native_id, summary, respond, self.share_turn and not desktop_only
        notice = "Approval requested: " + summary + "\nUse :allow " + token + " or :deny " + token + "\n"
        if desktop_only:
            print(notice, end="", flush=True)
        else:
            self.display(notice)
        return True

    def approval(self):
        return next(({"id": token, "summary": entry[1]} for token, entry in self.pending.items() if entry[3]), None)

    def retire_offers(self):
        self.share_turn = False
        for old, entry in list(self.pending.items()):
            if entry[3]:
                del self.pending[old]
                token = secrets.token_hex(24)
                self.pending[token] = (*entry[:3], False)
                # Keep the local user's original request actionable without
                # copying its description or new token to a new phone share.
                print("Desktop approval: " + entry[1] + "\nUse :allow " + token + " or :deny " + token, flush=True)

    def cancel(self, native_id):
        self.pending = {t: entry for t, entry in self.pending.items() if entry[0] != native_id}

    def decide(self, token, decision, *, local=False):
        if (not isinstance(token, str) or decision not in ("allow", "deny") or token not in self.pending
                or not (local or self.pending[token][3])):
            raise SessionError("No matching pending approval.")
        _, _, respond, _ = self.pending.pop(token)
        respond(decision == "allow")

    def send(self, text):
        text = prompt_text(text)
        if self.status != "idle" or self.pending:
            raise SessionError("The agent is not ready for a new message.")
        self.submit(text)
        self.has_turn = True
        self.share_turn = True
        self.status = "working"
        self.display("You: " + text + "\n")


class Codex(Provider):
    def __init__(self, write, display):
        super().__init__(write, display)
        self.thread = None
        self.turn = None
        self.requests = {}
        self.streamed = set()

    def request(self, method, params):
        req = uuid.uuid4().hex
        self.requests[req] = method
        self.write({"id": req, "method": method, "params": params})

    def start(self):
        self.request("initialize", {"clientInfo": {"name": "powr-session", "version": "1"}})

    def submit(self, text):
        self.request("turn/start", {"threadId": self.thread, "input": [{"type": "text", "text": text}]})

    def interrupt(self):
        if self.status != "working" or not self.turn:
            raise SessionError("No interruptible turn.")
        self.request("turn/interrupt", {"threadId": self.thread, "turnId": self.turn})
        self.status = "interrupting"
        self.pending.clear()

    def response(self, msg):
        method = self.requests.pop(msg.get("id"), None)
        if not method:
            return
        if "error" in msg:
            self.display(method + " failed: " + printable(msg["error"].get("message", "")) + "\n")
            if method in ("initialize", "thread/start", "thread/resume"):
                raise SessionError("Codex could not start a thread.")
            if method == "turn/start" and self.turn is None:
                self.status = "idle"
            if method == "turn/interrupt" and self.turn:
                self.status = "working"
            return
        result = msg["result"]
        if method == "initialize":
            self.write({"method": "initialized"})
            if self.resume_id:
                self.request("thread/resume", {"threadId": self.resume_id, "cwd": os.getcwd()})
            else:
                self.request("thread/start", {"cwd": os.getcwd()})
        elif method in ("thread/start", "thread/resume"):
            self.thread = result["thread"]["id"]
            if not isinstance(self.thread, str) or not self.thread:
                raise SessionError("Codex did not identify the new thread.")
            if self.resume_id and self.thread != self.resume_id:
                raise SessionError("Codex resumed a different thread.")
            self.status = "idle"

    def event(self, msg):
        method = msg.get("method")
        if not method:
            self.response(msg)
            return
        p = msg.get("params", {})
        if "id" in msg:
            native_id = msg["id"]
            if type(native_id) not in (str, int):
                raise SessionError("Invalid Codex request ID.")
            # File-change grants, terminal stdin, permission-profile changes and
            # persistent decisions have different semantics. Never translate them.
            choices = p.get("availableDecisions")
            if choices is None:
                choices = ["accept", "decline"]
            deny = "decline" if isinstance(choices, list) and "decline" in choices else "cancel"
            once = isinstance(choices, list) and "accept" in choices and deny in choices
            if (method == "item/commandExecution/requestApproval" and self.status == "working"
                    and self.turn and p.get("turnId") == self.turn and p.get("threadId") == self.thread
                    and p.get("kind", "command") == "command" and isinstance(p.get("command"), str)
                    and p["command"] and p.get("itemId") and once):
                def respond(allow):
                    self.write({"id": native_id, "result": {"decision": "accept" if allow else deny}})
                details = {key: val for key, val in p.items() if key not in ("availableDecisions", "commandActions",
                           "proposedExecpolicyAmendment", "proposedNetworkPolicyAmendments",
                           "threadId", "turnId", "itemId", "startedAtMs", "approvalId")}
                if deny == "cancel":
                    details["onDeny"] = "Cancel this turn"
                if self.offer(native_id, details, respond):
                    return
            self.write({"id": native_id, "error": {"code": -32601, "message": "Unsupported approval or request"}})
            return
        if not self.thread or p.get("threadId") != self.thread:
            return
        if method == "serverRequest/resolved":
            self.cancel(p.get("requestId"))
        elif method == "turn/started" and self.status == "working":
            self.turn = p["turn"]["id"]
        elif method == "turn/completed" and self.turn and p["turn"]["id"] == self.turn:
            self.turn = None
            self.pending.clear()
            self.streamed.clear()
            self.status = "idle"
            self.display("\n")
        elif method == "item/agentMessage/delta" and self.turn and p.get("turnId") == self.turn:
            self.display(printable(p["delta"]))
            self.streamed.add(p.get("itemId"))
        elif method == "item/completed" and self.turn and p.get("turnId") == self.turn:
            item = p["item"]
            if item.get("type") == "agentMessage":
                if item.get("id") not in self.streamed:
                    self.display(printable(item.get("text", "")))
                self.streamed.discard(item.get("id"))
                self.display("\n")
            elif item.get("type") == "commandExecution":
                self.display("$ " + printable(item.get("command", "")) + "\n")
                if item.get("aggregatedOutput"):
                    self.display(printable(item["aggregatedOutput"])[-16384:] + "\n")
        elif method == "error" and p.get("turnId") == self.turn:
            self.display(printable(p.get("error", {}).get("message", "")) + "\n")


class Claude(Provider):
    def __init__(self, write, display):
        super().__init__(write, display)
        self.session_id = str(uuid.uuid4())
        self.init_id = uuid.uuid4().hex
        self.interrupt_id = None

    def start(self):
        self.write({"type": "control_request", "request_id": self.init_id, "request": {"subtype": "initialize"}})

    def submit(self, text):
        self.write({"type": "user", "session_id": self.session_id, "parent_tool_use_id": None,
                    "message": {"role": "user", "content": [{"type": "text", "text": text}]}})

    def interrupt(self):
        if self.status != "working":
            raise SessionError("No interruptible turn.")
        self.interrupt_id = uuid.uuid4().hex
        self.write({"type": "control_request", "request_id": self.interrupt_id, "request": {"subtype": "interrupt"}})
        self.status = "interrupting"
        self.pending.clear()

    def event(self, msg):
        kind = msg.get("type")
        if msg.get("session_id") not in (None, self.session_id):
            raise SessionError("Claude session identity changed.")
        if kind == "control_response":
            r = msg["response"]
            if r.get("request_id") == self.init_id and self.status == "starting":
                if r.get("subtype") != "success":
                    raise SessionError("Claude stream initialization failed.")
                self.status = "idle"
            elif r.get("request_id") == self.interrupt_id and r.get("subtype") == "error" and self.status == "interrupting":
                self.status = "working"
            return
        if kind == "control_cancel_request":
            self.cancel(msg.get("request_id"))
        elif kind == "control_request":
            req, native_id = msg["request"], msg["request_id"]
            if not isinstance(native_id, str) or not native_id:
                raise SessionError("Invalid Claude control request.")
            args, tool = req.get("input"), req.get("tool_name")
            def respond(allow):
                result = ({"behavior": "allow", "updatedInput": args} if allow else
                          {"behavior": "deny", "message": "Permission denied"})
                self.write({"type": "control_response", "response": {"subtype": "success",
                            "request_id": native_id, "response": result}})
            if req.get("subtype") != "can_use_tool":
                self.write({"type": "control_response", "response": {"subtype": "error",
                            "request_id": native_id, "error": "Unsupported control request"}})
            elif not (self.status == "working" and tool in ("Bash", "Write", "Edit") and isinstance(args, dict)
                      and self.offer(native_id, {"tool": tool, "input": args}, respond)):
                respond(False)
        elif kind == "assistant" and self.status in ("working", "interrupting") and not msg.get("parent_tool_use_id"):
            for item in msg["message"].get("content", []):
                if item.get("type") == "text":
                    self.display(printable(item["text"]) + "\n")
        elif kind == "result" and self.status in ("working", "interrupting"):
            self.status = "idle"
            self.pending.clear()
            if msg.get("is_error"):
                self.display(printable(msg.get("result", "Claude turn failed.")) + "\n")


class Agy(Provider):
    """Google's bidirectional stream-json transport, one child and conversation."""

    supports_approval = False
    supports_interrupt = False

    def __init__(self, write, display):
        super().__init__(write, display)
        self.conversation = None
        self.streamed = False

    def start(self):
        # agy prints init before reading the first prompt. A CLI waiting for
        # an OAuth pasted code will never receive user text on this pipe.
        pass

    def submit(self, text):
        self.streamed = False
        self.write({"event": "user", "message": {"content": text}})

    def interrupt(self):
        raise SessionError("This protocol does not support a single-turn interrupt.")

    def event(self, msg):
        event = msg.get("event")
        if event == "init":
            identity = msg.get("conversation_id")
            if (self.conversation is not None or not isinstance(identity, str)
                    or str(uuid.UUID(identity)) != identity or not isinstance(msg.get("init"), dict)):
                raise SessionError("Invalid Antigravity session identity.")
            self.conversation = identity
            self.status = "idle"
            return
        if event not in ("step_update", "result"):
            raise SessionError("Unsupported Antigravity event.")
        payload = msg[event]
        if not self.conversation or payload.get("conversation_id") != self.conversation or self.status != "working":
            raise SessionError("Antigravity conversation changed.")
        if event == "step_update":
            if payload.get("step_type") == "agent_response" and isinstance(payload.get("text_delta"), str):
                self.display(printable(payload["text_delta"]))
                self.streamed = True
        else:
            if not self.streamed and isinstance(payload.get("response"), str):
                self.display(printable(payload["response"]))
            if payload.get("status") != "SUCCESS":
                self.display("\n" + printable(payload.get("error") or payload.get("status")))
            self.display("\n")
            self.status = "idle" if payload.get("status") == "SUCCESS" else "ended"


class AgyACP(Provider):
    """ACP session transport. The client advertises no filesystem, terminal or authentication tools."""

    supports_approval = False

    def __init__(self, write, display):
        super().__init__(write, display)
        self.session_id = None
        self.requests = {}
        self.requested_model = None

    def request(self, method, params):
        req = uuid.uuid4().hex
        self.requests[req] = method
        self.write({"jsonrpc": "2.0", "id": req, "method": method, "params": params})

    def start(self):
        self.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}})

    def submit(self, text):
        self.request("session/prompt", {"sessionId": self.session_id, "prompt": [{"type": "text", "text": text}]})

    def cancel_permissions(self):
        pending, self.pending = self.pending, {}
        for native_id, _, _, _ in pending.values():
            self.write({"jsonrpc": "2.0", "id": native_id, "result": {"outcome": {"outcome": "cancelled"}}})

    def interrupt(self):
        if self.status != "working":
            raise SessionError("No interruptible turn.")
        self.write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.session_id}})
        self.cancel_permissions()
        self.status = "interrupting"

    def event(self, msg):
        if msg.get("jsonrpc") != "2.0":
            raise SessionError("Invalid Antigravity ACP envelope.")
        method, params = msg.get("method"), msg.get("params") or {}
        if method and "id" in msg:
            if method == "session/request_permission" and self.session_id and params.get("sessionId") == self.session_id:
                options = params.get("options") or []
                allow = [o.get("optionId") for o in options if isinstance(o, dict) and o.get("kind") == "allow_once"]
                deny = [o.get("optionId") for o in options if isinstance(o, dict) and o.get("kind") == "reject_once"]
                tool = params.get("toolCall")
                if (self.status == "working" and isinstance(tool, dict) and tool.get("toolCallId")
                        and isinstance(tool.get("title"), str) and tool["title"] and len(allow) == len(deny) == 1
                        and all(isinstance(k, str) and k for k in (allow[0], deny[0])) and allow != deny
                        and all(sum(isinstance(o, dict) and o.get("optionId") == k for o in options) == 1
                                for k in (allow[0], deny[0]))):
                    def respond(accepted):
                        self.write({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": {
                                   "outcome": "selected", "optionId": allow[0] if accepted else deny[0]}}})
                    if self.offer(msg["id"], tool, respond, desktop_only=True):
                        return
                self.write({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": {"outcome": "cancelled"}}})
                self.display("Antigravity permission request declined. Use its native interactive terminal to review tools.\n")
            else:
                self.write({"jsonrpc": "2.0", "id": msg["id"],
                            "error": {"code": -32601, "message": "Client operation unavailable"}})
            return
        if method:
            if method == "session/update" and self.session_id and params.get("sessionId") == self.session_id:
                update = params.get("update") or {}
                content = update.get("content") or {}
                if (self.status in ("working", "interrupting") and update.get("sessionUpdate") == "agent_message_chunk"
                        and content.get("type") == "text" and isinstance(content.get("text"), str)):
                    self.display(printable(content["text"]))
            return
        request = self.requests.pop(msg.get("id"), None)
        if not request:
            return
        if "error" in msg:
            if request != "session/prompt":
                raise SessionError("Antigravity could not open a local ACP session. Sign in from its native terminal.")
            self.cancel_permissions()
            self.display(printable(msg["error"].get("message", "Antigravity turn failed.")) + "\n")
            self.status = "idle"
            return
        result = msg["result"]
        if request == "initialize":
            if result.get("protocolVersion") != 1:
                raise SessionError("Unsupported Antigravity ACP version.")
            self.request("session/new", {"cwd": os.getcwd(), "mcpServers": []})
        elif request == "session/new":
            value = result.get("sessionId")
            if not isinstance(value, str) or str(uuid.UUID(value)) != value:
                raise SessionError("Invalid Antigravity ACP session identity.")
            self.session_id = value
            if self.requested_model and (result.get("models") or {}).get("currentModelId") != self.requested_model:
                available = (result.get("models") or {}).get("availableModels", [])
                if not any(m.get("modelId") == self.requested_model for m in available):
                    raise SessionError("The configured Switchr model is unavailable in this Antigravity account.")
                self.request("session/set_model", {"sessionId": value, "modelId": self.requested_model})
            else:
                self.status = "idle"
        elif request == "session/set_model":
            self.status = "idle"
        elif request == "session/prompt":
            self.cancel_permissions()
            self.display("\n")
            self.status = "idle"
