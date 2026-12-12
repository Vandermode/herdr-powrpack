"""Move a whole tab in Herdr's versioned, per-machine layout.

Bundled into the sheet strip at install time. Only the local Core receives
requests. It routes remote IDs over the same connection as Herdr itself.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid


class MoveError(Exception):
    pass


def require(ok):
    if not ok:
        raise MoveError("The tab or space changed. Reopen the menu and try again.")


def terminals(node):
    address = (node.get("content") or {}).get("terminal")
    if address is not None:
        require(isinstance(address, str) and re.fullmatch(r"t[0-9a-z]+", address))
        yield address
    for child in node.get("children", []) + node.get("floating", []):
        yield from terminals(child)


def validate(request):
    machine = request["machine"]
    require(machine is None or isinstance(machine, str) and machine and "/" not in machine)
    prefix = machine + "/" if machine else ""
    ids = [request["source"], request["tab"], *request["terminals"]]
    if request["target"] is not None:
        ids.append(request["target"])
    for value in ids:
        require(isinstance(value, str) and value.startswith(prefix))
        key = value[len(prefix):]
        require(key and "/" not in key)
    return prefix


def plan(doc, request, prefix):
    def local(value):
        return value[len(prefix):]

    spaces = doc["spaces"]
    by_id = {s["id"]: s for s in spaces}
    require(len(by_id) == len(spaces))
    source = by_id.get(local(request["source"]))
    tab_id = local(request["tab"])
    require(source and sum(t["id"] == tab_id for s in spaces for t in s["tabs"]) == 1)
    tab = next((t for t in source["tabs"] if t["id"] == tab_id), None)
    require(tab and (len(source["tabs"]) > 1 or request.get("closeEmpty") is True))
    addresses = sorted(terminals(tab["root"]))
    require(len(set(addresses)) == len(addresses) and
            addresses == sorted(local(addr) for addr in request["terminals"]))
    if request["target"] is None:
        name = request["name"].strip()
        if not name or len(name) > 100 or not name.isprintable():
            raise MoveError("Enter a space name of 1 to 100 characters.")
        target = {"id": "sp" + uuid.uuid4().hex, "name": name,
                  "folder": source.get("folder", ""), "tabs": []}
        spaces.append(target)
    else:
        target = by_id.get(local(request["target"]))
        require(target and target is not source)
    source["tabs"].remove(tab)
    target["tabs"].append(tab)
    if not source["tabs"]:
        spaces.remove(source)
    return target["id"], addresses


def move(call, request):
    prefix = validate(request)
    route = {"name": "herdr-app", "on": request["machine"]}
    snapshot = call("doc.get", route)
    target, addresses = plan(snapshot["value"], request, prefix)
    # A single compare-and-swap. Never retry a stale layout or park a live pane.
    result = call("doc.set", dict(route, version=snapshot["version"], value=snapshot["value"]))
    answer = {"target": prefix + target}
    # Labels are recovery hints, not ownership. Never undo a committed move on
    # a delayed label response or write an older layout over another client.
    try:
        for address in addresses:
            if call("doc.get", route)["version"] != result["version"]:
                raise MoveError("Layout updated")
            call("terminal.label", {"terminal": prefix + address,
                                    "labels": {"herdr.space": target, "herdr.tab": request["tab"][len(prefix):]}})
    except Exception:
        answer["warning"] = "Tab moved. Core could not confirm all recovery labels."
    return answer


def main(request):
    binary = Path.home() / ".local/bin/hc"
    if not binary.is_file():
        binary = shutil.which("hc")
    if not binary or not os.path.isabs(binary):
        raise MoveError("Could not find Herdr Core (hc) on this computer.")
    proc = subprocess.Popen([binary, "connect"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)

    def call(method, params):
        payload = {"jsonrpc": "2.0", "id": method, "method": method, "params": params}
        proc.stdin.write(json.dumps(payload).encode() + b"\n")
        proc.stdin.flush()
        reply = json.loads(proc.stdout.readline(8 * 1024 * 1024))
        if reply.get("id") != method or "error" in reply:
            raise MoveError("Core rejected the move. Check the connection and reopen the menu.")
        return reply["result"]

    try:
        require(call("hello", {"generation": 1})["generation"] == 1)
        return move(call, request)
    finally:
        proc.stdin.close()
        proc.stdout.close()
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


if __name__ == "__main__":
    try:
        print(json.dumps(main(json.loads(sys.argv[1]))))
    except MoveError as error:
        print(json.dumps({"error": str(error)}))
    except Exception:
        print(json.dumps({"error": "Move unconfirmed. Check the tab location and Core connection."}))
