"""Offline CLI integration fixture. Run in a network namespace containing only lo."""

import argparse
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from powr_session import launch


class CannedModel(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.startswith("/v1/responses"):
            items = data.get("input", [])
            last = next((i for i in range(len(items)-1, -1, -1) if items[i].get("role") == "user"), 0)
            wants = "REQUEST_OFFLINE_APPROVAL" in json.dumps(items[last:])
            handled = any(item.get("type") == "function_call_output" for item in items[last:])
            reply = self.reply("Codex", items, items[last:])
            if wants and not handled:
                item = {"type": "function_call", "id": "fc1", "call_id": "call1", "name": "exec_command",
                        "arguments": json.dumps({"cmd": "printf offline-probe", "sandbox_permissions": "require_escalated",
                                                 "justification": "Offline integration test"})}
            else:
                item = {"type": "message", "id": "m1", "role": "assistant",
                        "content": [{"type": "output_text", "text": reply}]}
            events = [("response.created", {"response": {"id": "r1", "object": "response", "status": "in_progress"}}),
                      ("response.output_item.added", {"output_index": 0, "item": item}),
                      ("response.output_item.done", {"output_index": 0, "item": item}),
                      ("response.completed", {"response": {"id": "r1", "status": "completed", "output": [item],
                       "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}})]
        elif self.path.startswith("/v1/messages"):
            messages = data.get("messages", [])
            wants = "REQUEST_OFFLINE_APPROVAL" in json.dumps(messages[-1:])
            handled = any("tool_result" in json.dumps(m.get("content")) for m in messages[-1:])
            reply = self.reply("Claude", messages, messages[-1:])
            ask = wants and not handled
            block = {"type": "tool_use", "id": "tool1", "name": "Write", "input": {}} if ask else {"type": "text", "text": ""}
            delta = ({"type": "input_json_delta", "partial_json": json.dumps({
                     "file_path": str(self.server.marker), "content": "approved once"})}
                     if ask else {"type": "text_delta", "text": reply})
            msg = {"id": "m1", "type": "message", "role": "assistant", "model": data["model"],
                   "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 0}}
            events = [("message_start", {"message": msg}), ("content_block_start", {"index": 0, "content_block": block}),
                      ("content_block_delta", {"index": 0, "delta": delta}), ("content_block_stop", {"index": 0}),
                      ("message_delta", {"delta": {"stop_reason": "tool_use" if ask else "end_turn", "stop_sequence": None},
                                         "usage": {"output_tokens": 1}}), ("message_stop", {})]
        elif self.path.startswith("/v1beta/models/"):
            messages = data.get("contents", [])
            reply = self.reply("Antigravity", messages, messages[-1:])
            if "REQUEST_DESKTOP_APPROVAL" in json.dumps(messages[-1:]) and "functionResponse" not in json.dumps(messages[-1:]):
                part = {"functionCall": {"name": "run_command", "args": {
                        "CommandLine": "printf 'desktop approved' > " + str(self.server.marker.with_name("agy-approved-write")),
                        "toolSummary": "Write the isolated desktop approval marker", "WaitMsBeforeAsync": 1000}}}
            else:
                part = {"text": reply}
            event = {"candidates": [{"content": {"role": "model", "parts": [part]},
                                     "finishReason": "STOP", "index": 0}],
                     "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 2, "totalTokenCount": 6}}
            self.send_events("data: " + json.dumps(event) + "\n\n")
            return
        else:
            self.send_error(404)
            return
        self.send_events("".join("event: " + name + "\ndata: " + json.dumps({"type": name, **v}) + "\n\n"
                                 for name, v in events))

    def reply(self, app, messages, latest):
        prompt = json.dumps(latest)
        if "WAIT_OFFLINE_CANCEL" in prompt:
            time.sleep(12)
        if "RECALL_OFFLINE_CONTEXT" in prompt:
            return "Previous context present." if "REMEMBER_OFFLINE_MARKER" in json.dumps(messages) else "Context missing."
        return f"Offline {app} reply."

    def send_events(self, text):
        body = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


def fixture_profile(app, root, port, name):
    homes = root / "agents" / app
    home = homes / ("home" if name == "offline" else "home-alternate")
    home.mkdir(parents=True, exist_ok=True)
    work = homes / "project"
    work.mkdir(exist_ok=True)
    env = {k: os.environ[k] for k in ("PATH", "HC_TERMINAL_ID", "HC_TERMINAL_SOCKET", "XDG_RUNTIME_DIR")}
    env.update(HOME=str(home), TERM="xterm", DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
               XDG_CONFIG_HOME=str(home/"config"), XDG_DATA_HOME=str(home/"data"), XDG_STATE_HOME=str(home/"state"),
               XDG_CACHE_HOME=str(home/"cache"))
    url = f"http://127.0.0.1:{port}"
    if app == "codex":
        folder = home / ".codex"
        folder.mkdir(exist_ok=True)
        (folder / "config.toml").write_text(
            'model = "gpt-5.2"\nmodel_provider = "fixture"\napproval_policy = "on-request"\nsandbox_mode = "read-only"\n'
            f'[model_providers.fixture]\nname = "fixture"\nbase_url = "{url}/v1"\nwire_api = "responses"\n')
        env["CODEX_HOME"] = str(folder)
    elif app == "claude":
        env.update(CLAUDE_CONFIG_DIR=str(home / ".claude"), ANTHROPIC_BASE_URL=url, ANTHROPIC_API_KEY="offline-invalid")
    else:
        settings = home / ".gemini/antigravity-cli"
        settings.mkdir(parents=True, exist_ok=True)
        (settings / "settings.json").write_text(json.dumps({"modelProvider": "gemini", "permissions": {"ask": ["command(*)"]}}))
        env.update(GEMINI_API_KEY="offline-invalid", GOOGLE_GEMINI_BASE_URL=url)
    binary = os.environ.get("POWR_TEST_" + app.upper()) or shutil.which(app)
    if not binary:
        raise SystemExit("Missing fixture CLI: " + app)
    return ([binary, "--model", "gemini-4-neon-low"] if app == "agy" else [binary]), env


def fixture_agent(app, root, port):
    argv, env = fixture_profile(app, root, port, "offline")
    os.chdir(root / "agents" / app / "project")
    def prepare_move(kind, source, name, saved, source_env):
        if kind != app or name not in ("offline", "offline-b") or source == name:
            raise ValueError("The fixture has two local profiles, offline and offline-b.")
        args, target = fixture_profile(app, root, port, name)
        key = "CODEX_HOME" if app == "codex" else "CLAUDE_CONFIG_DIR"
        source_config, target_config = Path(source_env[key]), Path(target[key])
        target_config.mkdir(exist_ok=True)
        store = "sessions" if app == "codex" else "projects"
        if not (target_config/store).exists():
            (target_config/store).symlink_to((source_config/store).resolve())
        if saved and (target_config/store).resolve() != (source_config/store).resolve():
            raise ValueError("Fixture profiles do not share the source transcript.")
        return args, target
    launch(app, "offline", argv, env, prepare_move=prepare_move)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("model", "codex", "claude", "agy"))
    parser.add_argument("root", type=Path, help="private test directory under /tmp")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if ({name for _, name in socket.if_nameindex()} != {"lo"} or not root.is_relative_to("/tmp")
            or root == Path("/tmp") or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077):
        raise SystemExit("Use a loopback-only network namespace and a private disposable /tmp directory.")
    if args.command == "model":
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), CannedModel) as model:
            model.marker = root / "approved-write"
            (root / "model-port").write_text(str(model.server_port))
            model.serve_forever()
    else:
        fixture_agent(args.command, root, int((root / "model-port").read_text()))
