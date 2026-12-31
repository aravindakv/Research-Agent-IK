"""A local imitation of the Claude Messages API, for testing the real `claude` command without a login.

It answers the way Claude Code expects with --json-schema: a streamed StructuredOutput tool call. The answer
for each research node comes from the same scripted logic as LLM_PROVIDER=fake (common.llm.DEFAULT_SCRIPT),
so the whole stack can run through Claude Code with no question leaving the computer.

    python tests/contract/imitation_api.py 8899        # then ANTHROPIC_BASE_URL=http://127.0.0.1:8899
"""
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def scripted_answer(system: str, user: str) -> dict:
    from common.llm import DEFAULT_SCRIPT
    m = re.search(r"NODE:\s*(\w+)", system)
    item = DEFAULT_SCRIPT.get(m.group(1) if m else "", {})
    if m and m.group(1) == "ground":                     # Claude Code may append its own text after our JSON
        start = user.find("[")
        user = json.dumps(json.JSONDecoder().raw_decode(user[start:])[0]) if start >= 0 else "[]"
    out = item(system, user) if callable(item) else item
    if m and m.group(1) == "judge":                      # structured-output form of source_usefulness
        out = dict(out, source_usefulness=[])
    if m and m.group(1) == "plan":                       # schema form: args only has known keys
        for s in out["steps"]:
            s["args"] = {k: v for k, v in s["args"].items() if k in ("query", "k", "jql", "sources")}
    return out


class Api(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: list[dict] = []
    status, answer, wait = 200, None, 0.0            # answer None = scripted per node

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        Api.seen.append(body | {"login": self.headers.get("authorization"), "key": self.headers.get("x-api-key")})
        time.sleep(Api.wait)
        if Api.status != 200:
            return self.send("application/json", json.dumps({"type": "error", "error": {"type": "rate_limit_error",
                                                                                        "message": "no"}}))
        system = json.dumps(body.get("system", ""))
        system = json.loads(system) if isinstance(body.get("system"), str) else \
            "\n".join(b.get("text", "") for b in body.get("system", []) if isinstance(b, dict))
        user = ""
        for msg in body.get("messages", []):
            c = msg.get("content")
            user += c if isinstance(c, str) else "".join(b.get("text", "") for b in c if isinstance(b, dict))
        out = Api.answer if Api.answer is not None else scripted_answer(system, user)
        used = {"input_tokens": len(system + user) // 4, "cache_read_input_tokens": 0, "output_tokens": 1}
        start = {"id": "m", "type": "message", "role": "assistant", "model": body["model"], "content": [],
                 "stop_reason": None, "stop_sequence": None, "usage": used}
        block = {"type": "tool_use", "id": "t1", "name": "StructuredOutput", "input": {}}
        events = [("message_start", {"message": start}),
                  ("content_block_start", {"index": 0, "content_block": block}),
                  ("content_block_delta", {"index": 0, "delta": {"type": "input_json_delta", "partial_json": json.dumps(out)}}),
                  ("content_block_stop", {"index": 0}),
                  ("message_delta", {"delta": {"stop_reason": "tool_use", "stop_sequence": None},
                                     "usage": {"output_tokens": len(json.dumps(out)) // 4}}),
                  ("message_stop", {})]
        self.send("text/event-stream", "".join(f"event: {n}\ndata: {json.dumps({'type': n} | p)}\n\n" for n, p in events))

    def send(self, kind, text):
        self.send_response(Api.status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(text.encode())))
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self, *_):
        pass


def start(port: int = 0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    s = start(int(sys.argv[1]) if len(sys.argv) > 1 else 8899)
    print(f"imitation Claude API on http://127.0.0.1:{s.server_port}", flush=True)
    threading.Event().wait()
