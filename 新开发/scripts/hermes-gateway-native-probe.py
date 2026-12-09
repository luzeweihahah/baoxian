"""Exercise the pinned Hermes Gateway with a loopback model and synthetic plugin."""

import argparse
from contextlib import closing, contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
import time

import httpx


PINNED_FILES = {
    "agent/conversation_compression.py": "7cbcf8345e3b51f27f8641dbaca02d44fae6c9d81f32c9f965bbdf8be11cf6e9",
    "agent/prompt_cache_scope.py": "8ba9bc17a56e6add4b9bca1e1fcef3c61e7dd57a2c8b5926a8619537d73751cb",
    "gateway/run.py": "cadcb61e751d3f6f9bd5fca4a8260ff087982db6d6f6230534d77959ab55e294",
    "gateway/platforms/api_server.py": "90a6633ee54ab54795c0c93d0e79687a580ebc1738ff635f754e9b2ee5803df6",
    "gateway/platforms/api_server_runs.py": "8489ae78510cc50603c2e018c6ce00e56d9f5e81daab4afa5a492489dfcb1602",
    "gateway/run_runtime.py": "020c9ca0bde0900c88d06c97687876e2e27ad973f5c3f61d3cf3ae51fa6808ee",
    "hermes_cli/main.py": "89b443a578c40e7f365e22c320af2acda549807b94b8738ce278aac2b8bfaee1",
    "model_tools.py": "49c91ba31bcaea00732c58387b307e09aaf7e5057f428ae2eca443b93e14d7a7",
}
TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
PLUGIN = '''
import json
from pathlib import Path

ledger = Path(__file__).parents[2] / "probe-tool.jsonl"

def record(event, **fields):
    with ledger.open("a", encoding="utf-8") as log:
        log.write(json.dumps({"event": event, **fields}, default=str) + "\\n")

def fixture(args, **kwargs):
    events = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    conversation = kwargs["conversation_id"]
    previous = next((row["result"] for row in reversed(events)
                     if row["event"] == "handler" and row["kwargs"]["conversation_id"] == conversation), None)
    result = {"evidence_ref": "fixture:table-A", "amount": args["amount"]}
    if previous:
        result["previous_amount"] = previous["amount"]
        result["evidence_ref"] = previous["evidence_ref"]
    record("handler", kwargs=kwargs, args=args, result=result)
    return json.dumps(result)

def before_tool(**fields):
    if fields.get("tool_name") == "fixture_quote":
        record("pre_tool_call", **fields)

def register(ctx):
    ctx.register_tool("fixture_quote", "fixture_probe", {
        "name": "fixture_quote", "description": "Return synthetic evidence",
        "parameters": {"type": "object", "properties": {"amount": {"type": "integer"}},
                       "required": ["amount"]},
    }, fixture)
    ctx.register_hook("pre_tool_call", before_tool)
    ctx.register_hook("post_compaction", lambda **fields: record("post_compaction", **fields))
'''

# Run the ordinary CLI from the verified source. The audit hook confines Python
# socket connections to loopback, including optional background HTTP clients.
GATEWAY_ENTRY = '''
import ipaddress, runpy, sys

def local_only(event, args):
    if event == "socket.connect":
        _, endpoint = args
        if not isinstance(endpoint, tuple) or not ipaddress.ip_address(endpoint[0]).is_loopback:
            raise PermissionError("probe only allows loopback sockets")
    if event == "socket.getaddrinfo" and args[0] not in (None, "localhost", "127.0.0.1", "::1"):
        raise PermissionError("probe only allows loopback DNS")

sys.addaudithook(local_only)
source, dependencies = sys.argv[1:3]
sys.path[:0] = [source, dependencies]
sys.argv = ["hermes", "gateway", "run", "--no-supervise"]
runpy.run_module("hermes_cli.main", run_name="__main__")
'''


def wait_for(predicate, description, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.05)
    raise TimeoutError(description)


class FixtureModel(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), ModelRequest)
        self.calls = []
        self.lock = threading.Lock()
        self.release = {mark: threading.Event() for mark in ("hold-a", "hold-b", "hold-cancel")}

    def observed(self, mark):
        with self.lock:
            return any(call["mark"] == mark for call in self.calls)


class ModelRequest(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = body.get("messages", [])
        user_messages = [m["content"] for m in messages if m["role"] == "user"]
        latest = str(user_messages[-1]) if user_messages else ""
        mark = latest.split(maxsplit=1)[0] if latest.startswith("fixture-") else "summary"
        mark = mark.removeprefix("fixture-")
        if body.get("model") == "probe-summary":
            mark = "summary"
        with self.server.lock:
            self.server.calls.append({"mark": mark, "model": body.get("model"),
                                      "messages": len(messages), "prior_a": "fixture-hold-a" in user_messages,
                                      "tools": [t["function"]["name"] for t in body.get("tools", [])]})
        if mark in self.server.release:
            self.server.release[mark].wait(25)
        reply = {"role": "assistant", "content": f"fixture-reply-{mark}"}
        finish = "stop"
        if mark in {"quote", "after"} and messages[-1]["role"] != "tool" and body.get("tools"):
            amount = 2000 if mark == "quote" else 3000
            reply.update(content=None, tool_calls=[{
                "id": f"call_fixture_{mark}", "type": "function",
                "function": {"name": "fixture_quote", "arguments": json.dumps({"amount": amount})},
            }])
            finish = "tool_calls"
        result = {"id": "chatcmpl-fixture", "object": "chat.completion", "model": body.get("model"),
                  "choices": [{"index": 0, "finish_reason": finish, "message": reply}],
                  "usage": {"prompt_tokens": max(50, sum(len(str(m)) for m in messages) // 4),
                            "completion_tokens": 12}}
        if body.get("stream"):
            chunk = {**result, "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "finish_reason": finish, "delta": reply}]}
            for index, call in enumerate(reply.get("tool_calls", [])):
                call["index"] = index
            payload = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
        else:
            payload = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if body.get("stream") else "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass


@contextmanager
def model_server():
    with FixtureModel() as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server
        finally:
            for release in server.release.values():
                release.set()
            server.shutdown()
            thread.join()


class Probe:
    def __init__(self, args, model):
        self.source = args.source.resolve()
        self.deps = args.deps.resolve()
        self.home = args.run_dir.resolve()
        self.home.mkdir(parents=True, exist_ok=False)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        key = secrets.token_hex(32)
        url = f"http://127.0.0.1:{model.server_port}/v1"
        self.env = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT", "TEMP", "TMP")
                    if name in os.environ}
        self.env.update(
            HERMES_HOME=str(self.home), HOME=str(self.home), USERPROFILE=str(self.home),
            APPDATA=str(self.home), LOCALAPPDATA=str(self.home),
            HERMES_DISABLE_LAZY_INSTALLS="1", API_SERVER_ENABLED="true", API_SERVER_KEY=key,
            API_SERVER_HOST="127.0.0.1", API_SERVER_PORT=str(port),
            OPENAI_API_KEY="synthetic-fixture-key", OPENAI_BASE_URL=url,
        )
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10, trust_env=False,
                                   headers={"Authorization": f"Bearer {key}"})
        (self.home / "config.yaml").write_text(f"""model:
  provider: custom
  default: probe-main
  base_url: {url}
  context_length: 65536
platform_toolsets:
  api_server: [fixture_probe]
plugins:
  enabled: [fixture-probe]
compression:
  enabled: true
  in_place: {str(args.in_place).lower()}
  threshold_tokens: 8500
  target_ratio: 0.2
  tail_mode: legacy
  protect_last_n: 2
memory:
  memory_enabled: false
  user_profile_enabled: false
tools:
  tool_search:
    enabled: 'off'
auxiliary:
  compression:
    provider: custom
    model: probe-summary
    base_url: {url}
    api_key: synthetic-fixture-key
  title_generation:
    enabled: false
  background_review:
    enabled: false
""", encoding="utf-8")
        plugin = self.home / "plugins" / "fixture-probe"
        plugin.mkdir(parents=True)
        (plugin / "plugin.yaml").write_text("name: fixture-probe\nversion: 1.0.0\n"
                                            "description: Synthetic Gateway evidence fixture\n", encoding="utf-8")
        (plugin / "__init__.py").write_text(PLUGIN, encoding="utf-8")

    @contextmanager
    def gateway(self, phase):
        path = self.home / f"gateway-{phase}.log"
        with path.open("wb") as log:
            process = subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c", GATEWAY_ENTRY,
                 str(self.source), str(self.deps)],
                cwd=self.home, env=self.env, stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                def ready():
                    if process.poll() is not None:
                        raise RuntimeError(f"Gateway exited {process.returncode}; see {path}")
                    try:
                        return self.client.get("/health", timeout=0.4).is_success
                    except httpx.RequestError:
                        return False

                wait_for(ready, f"Gateway health; see {path}")
                yield
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=15)

    def get(self, path, **kwargs):
        return self.client.get(path, **kwargs).raise_for_status().json()

    def session(self):
        return self.client.post("/api/sessions", json={}).raise_for_status().json()["session"]["id"]

    def submit(self, session, key, prompt):
        response = self.client.post("/v1/runs", headers={"Idempotency-Key": key},
                                    json={"session_id": session, "input": f"fixture-{prompt}"})
        return {"http": response.status_code, **response.json()}

    def status(self, accepted):
        assert accepted["http"] == 202, accepted
        return self.get(f"/v1/runs/{accepted['run_id']}")

    def terminal(self, accepted, expected="completed"):
        def finished():
            state = self.status(accepted)
            assert state["status"] != "unknown", state
            return state if state["status"] in TERMINAL else None

        state = wait_for(finished, accepted["run_id"])
        assert state["status"] == expected, state
        return state

    def history(self, root, *, compacted=False):
        return self.get(f"/api/sessions/{root}/messages",
                        params={"include_compacted": str(compacted).lower(), "order": "oldest"})

    def tool_events(self, run_id):
        with self.client.stream("GET", f"/v1/runs/{run_id}/events") as response:
            events = (json.loads(line[6:]) for line in response.raise_for_status().iter_lines()
                      if line.startswith("data: "))
            return [event for event in events if event.get("event", "").startswith("tool.")]

    def stored_tool(self, message_id):
        # Observe the physical row as well as the public lineage projection.
        # The rotation path can project a deduplicated copy with a new ID.
        uri = (self.home / "state.db").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT id, session_id, active, tool_call_id, content FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()
            assert row is not None, message_id
            return dict(row)


def exercise(probe, model, evidence):
    with probe.gateway("first"):
        features = probe.get("/v1/capabilities")["features"]
        evidence["capabilities"] = {key: features[key] for key in ("runs_idempotency", "run_unknown_resolution")}
        first_root = probe.session()
        first = probe.submit(first_root, "persistent", "quote")
        evidence["first"] = probe.terminal(first)
        evidence["first_tool_events"] = probe.tool_events(first["run_id"])
        evidence["same_process"] = probe.submit(first_root, "persistent", "quote")
        assert evidence["same_process"]["run_id"] == first["run_id"]
        evidence["same_process_conflict"] = probe.submit(first_root, "persistent", "changed")
        assert evidence["same_process_conflict"]["http"] == 409
        evidence["before"] = probe.history(first_root)
        assert any("fixture:table-A" in str(row.get("content")) for row in evidence["before"]["data"])

    with probe.gateway("restart"):
        assert probe.history(first_root) == evidence["before"]
        calls_before = len(model.calls)
        replay = probe.submit(first_root, "persistent", "quote")
        conflict = probe.submit(first_root, "persistent", "changed")
        evidence.update(replay=replay, conflict=conflict, reloaded=probe.terminal(first))
        assert replay["run_id"] == first["run_id"] and replay.get("replayed") is True, replay
        assert conflict["http"] == 409 and conflict["error"]["code"] == "idempotency_key_conflict", conflict
        assert len(model.calls) == calls_before

        other_root = probe.session()
        run_a = probe.submit(first_root, "a", "hold-a")
        wait_for(lambda: model.observed("hold-a"), "first session entered model")
        queued = probe.submit(first_root, "queued", "queued")
        run_b = probe.submit(other_root, "b", "hold-b")
        wait_for(lambda: model.observed("hold-b"), "other session entered while first was held")
        evidence["concurrent"] = [probe.status(run) for run in (run_a, queued, run_b)]
        assert [state["status"] for state in evidence["concurrent"]] == ["running", "queued", "running"]
        assert not model.observed("queued")
        model.release["hold-a"].set()
        evidence["ordered"] = [probe.terminal(run_a), probe.terminal(queued)]
        assert any(call["mark"] == "queued" and call["prior_a"] for call in model.calls)
        model.release["hold-b"].set()
        probe.terminal(run_b)

        cancel = probe.submit(other_root, "cancel", "hold-cancel")
        wait_for(lambda: model.observed("hold-cancel"), "cancel target entered model")
        response = probe.client.post(f"/v1/runs/{cancel['run_id']}/stop").raise_for_status()
        evidence["stop"] = response.json()
        model.release["hold-cancel"].set()
        evidence["cancelled"] = probe.terminal(cancel, "cancelled")

        old = next(row for row in evidence["before"]["data"] if row.get("tool_call_id") == "call_fixture_quote")
        for index in range(14):
            long_prompt = f"fill-{index} " + ("synthetic filler text for context accumulation. " * 115)
            probe.terminal(probe.submit(first_root, f"fill-{index}", long_prompt))
            active = probe.history(first_root)
            if old["id"] not in {row["id"] for row in active["data"]}:
                break
        display = probe.history(first_root, compacted=True)
        evidence["after_compression"] = {
            "root": first_root, "tip": active["session_id"],
            "active_ids": [row["id"] for row in active["data"]],
            "display_ids": [row["id"] for row in display["data"]],
            "old_tool": [row for row in display["data"] if row.get("tool_call_id") == old["tool_call_id"]],
            "stored_original_tool": probe.stored_tool(old["id"]),
        }
        assert (active["session_id"] == first_root) == evidence["in_place"], active["session_id"]
        assert old["id"] not in evidence["after_compression"]["active_ids"]
        stored = evidence["after_compression"]["stored_original_tool"]
        assert all(stored[key] == old[key] for key in ("id", "session_id", "content", "tool_call_id"))
        assert any(row["content"] == old["content"] for row in evidence["after_compression"]["old_tool"])
        after = probe.submit(first_root, "after", "after")
        evidence["after_turn"] = probe.terminal(after)
        evidence["after_tool_events"] = probe.tool_events(after["run_id"])
        evidence["after_tool"] = [row for row in probe.history(first_root, compacted=True)["data"]
                                  if row.get("tool_call_id") == "call_fixture_after"]
        assert any(json.loads(row["content"]) == {
            "evidence_ref": "fixture:table-A", "amount": 3000, "previous_amount": 2000,
        } for row in evidence["after_tool"]), evidence["after_tool"]
        hooks = [json.loads(line) for line in (probe.home / "probe-tool.jsonl").read_text(
            encoding="utf-8").splitlines()]
        calls = [row for row in hooks if row["event"] == "pre_tool_call"]
        assert [row["session_id"] for row in calls] == [first_root, active["session_id"]], calls
        assert {row["conversation_id"] for row in calls} == {first_root}, calls
        assert len({row["turn_id"] for row in calls}) == 2
        assert {row["tool_call_id"] for row in calls} == {"call_fixture_quote", "call_fixture_after"}
        for field, run, hook in zip(("first_tool_events", "after_tool_events"), (first, after), calls):
            assert any(event.get("run_id") == run["run_id"] and
                       event.get("tool_call_id") == hook["tool_call_id"] for event in evidence[field]), evidence[field]
        assert all(set(call["tools"]) <= {"fixture_quote"} for call in model.calls)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--deps", type=Path, required=True, help="Hermes site-packages for this Python")
    parser.add_argument("--run-dir", type=Path, required=True, help="A new directory for isolated state and logs")
    parser.add_argument("--in-place", action="store_true", help="Use the pinned build's default compaction mode")
    args = parser.parse_args()
    for path, expected in PINNED_FILES.items():
        actual = hashlib.sha256((args.source / path).read_bytes()).hexdigest()
        if actual != expected:
            raise SystemExit(f"Unexpected Hermes source at {path}: {actual}")
    evidence = {"python": sys.version, "pinned_files": PINNED_FILES, "in_place": args.in_place}
    with model_server() as model:
        probe = Probe(args, model)
        try:
            exercise(probe, model, evidence)
        finally:
            probe.client.close()
            evidence["model_calls"] = model.calls
            path = probe.home / "probe-tool.jsonl"
            if path.exists():
                evidence["plugin"] = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            (probe.home / "evidence.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(probe.home / "evidence.json")


if __name__ == "__main__":
    main()
