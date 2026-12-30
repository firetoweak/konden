"""A deterministic ACP peer: cancellation deliberately leaves its command alive."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")

lock = threading.Lock()
cancelled = threading.Event()
choices = {}
active = None
session = "fixture-session"
modes_set = []
selection = {"engine": "basic", "depth": "low"}


def options():
    levels = ["low", "deep"] if selection["engine"] == "plus" else ["low"]
    return {"configOptions": [
        {"type": "select", "category": category, "id": key, "currentValue": selection[key],
         "options": [{"value": v, "name": v.title()} for v in values]}
        for category, key, values in (("model", "engine", ["basic", "plus"]), ("thought_level", "depth", levels))
    ]}


def send(message):
    with lock:
        print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


def reply(identity, result):
    send({"id": identity, "result": result})


def prompt(identity, params):
    text = params["prompt"][0]["text"]
    if text == "RPC_ERROR":
        send({"id": identity, "error": {"code": -32603, "message": "Internal error"}})
        return
    if "ENV" in text:
        Path("env.json").write_text(json.dumps({
            "antigravity_host": os.environ.get("ANTIGRAVITY_LS_ADDRESS"),
            "custom_token": os.environ.get("CUSTOM_TOKEN"),
            "modes_set": modes_set,
            "selection": selection,
        }), encoding="utf-8")
        send({"method": "session/update", "params": {"sessionId": session,
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "env-ok"}}}})
        reply(identity, {"stopReason": "end_turn"})
        return
    if "COMMAND" in text:
        script = "import time;from pathlib import Path;Path('command-started').write_text('yes');time.sleep(2);Path('late-write').write_text('survived')"
        subprocess.Popen([sys._base_executable, "-I", "-S", "-c", script],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        while not Path("command-started").exists():
            time.sleep(.01)
        send({"method": "session/update", "params": {"sessionId": session,
            "update": {"sessionUpdate": "tool_call", "toolCallId": "command", "title": "正在运行命令", "kind": "execute"}}})
        cancelled.wait()
        reply(identity, {"stopReason": "cancelled"})
        return
    if "PERMISSION" in text:
        for request_id in (1, "1"):
            choices[request_id] = threading.Event()
            send({"id": request_id, "method": "session/request_permission", "params": {"sessionId": session,
                "toolCall": {"toolCallId": "edit", "kind": "edit", "title": "修改文件", "locations": [{"path": "result.txt"}]},
                "options": [{"optionId": option, "name": option, "kind": option} for option in ("allow_once", "allow_always", "reject_once", "reject_always")]}})
        for event in choices.values():
            event.wait()
    text = "continued" if Path("resumed").exists() else "finished"
    send({"method": "session/update", "params": {"sessionId": session,
        "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})
    reply(identity, {"stopReason": "end_turn"})


for line in sys.stdin:
    message = json.loads(line)
    method, identity = message.get("method"), message.get("id")
    if method == "initialize":
        reply(identity, {"protocolVersion": 1, "agentCapabilities": {"sessionCapabilities": {"resume": {}, "close": {}}}, "agentInfo": {"name": "fixture"}})
    elif method == "session/new":
        reply(identity, {"sessionId": session, **options()})
    elif method == "session/set_config_option":
        params = message["params"]
        selection[params["configId"]] = params["value"]
        reply(identity, options())
    elif method == "session/resume":
        if Path("busy").exists():
            send({"id": identity, "error": {"code": -32600, "message": "Busy", "data": {"reason": "thread_active_writer"}}})
        else:
            Path("resumed").write_text("yes")
            reply(identity, options())
    elif method == "session/set_mode":
        modes_set.append(message["params"]["modeId"])
        reply(identity, {})
    elif method == "session/prompt":
        active = threading.Thread(target=prompt, args=(identity, message["params"]), daemon=True)
        active.start()
    elif method == "session/cancel":
        cancelled.set()
        for event in choices.values():
            event.set()
    elif method == "session/close":
        if Path("close-error").exists():
            send({"id": identity, "error": {"code": -32603, "message": "Close failed"}})
        else:
            reply(identity, {})
        break
    elif method is None:
        Path(f"decision-{type(identity).__name__}.json").write_text(json.dumps(message["result"]))
        choices[identity].set()
    else:
        raise ValueError(method)
