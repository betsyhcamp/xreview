"""Stand-in for the model API, so the real codex binary runs one shell
command per turn with no model calls or credits.

Usage: stand_in_model.py <folder>. It serves on 127.0.0.1, writes the port
to <folder>/port and logs each request to <folder>/requests.jsonl. It
answers a turn's first request with a call running the text of
<folder>/probe.sh, read afresh for each turn, and the request carrying that
command's output with a reply holding the output. Its requests follow
codex-cli 0.177.4's: tools arrive in the input, and shell commands run
through a JavaScript `exec` tool calling `tools.exec_command`.
"""

import http.server
import json
from pathlib import Path
import sys
import threading

HERE = Path(sys.argv[1])
LOG = HERE / "requests.jsonl"
lock = threading.Lock()
counter = [0]


def sse(handler, events: list[dict]) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Cache-Control", "no-cache")
    handler.end_headers()
    for event in events:
        chunk = f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
        handler.wfile.write(chunk.encode())
        handler.wfile.flush()


def tool_call(command: str, call_id: str) -> dict:
    args = {"cmd": command, "yield_time_ms": 30000}
    source = (
        f"const r = await tools.exec_command({json.dumps(args)});\n"
        "text(typeof r === 'string' ? r : JSON.stringify(r));\n"
    )
    return {
        "type": "custom_tool_call",
        "name": "exec",
        "input": source,
        "call_id": call_id,
    }


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def record(self, body) -> None:
        with lock, LOG.open("a") as log:
            entry = {"method": self.command, "path": self.path, "body": body}
            log.write(json.dumps(entry) + "\n")

    def do_GET(self) -> None:
        self.record(None)
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw)
        except ValueError:
            self.record(None)
            self.send_response(400)
            self.end_headers()
            return
        self.record(body)
        if not self.path.endswith("/responses"):
            self.send_response(404)
            self.end_headers()
            return
        with lock:
            counter[0] += 1
            n = counter[0]
        items = body.get("input") or []
        last = items[-1] if items else {}
        rid = f"resp_{n}"
        events = [{"type": "response.created", "response": {"id": rid}}]
        if str(last.get("type", "")).endswith("_output"):
            output = last.get("output")
            if not isinstance(output, str):
                output = json.dumps(output)
            message = {
                "type": "message",
                "role": "assistant",
                "id": f"msg_{n}",
                "content": [
                    {"type": "output_text", "text": "OUTPUT:\n" + output}
                ],
            }
            events.append(
                {"type": "response.output_item.done", "item": message}
            )
        else:
            probe = (HERE / "probe.sh").read_text()
            call = tool_call(probe, f"call_{n}")
            events.append({"type": "response.output_item.done", "item": call})
        usage = {
            "input_tokens": 0,
            "input_tokens_details": None,
            "output_tokens": 0,
            "output_tokens_details": None,
            "total_tokens": 0,
        }
        events.append(
            {
                "type": "response.completed",
                "response": {"id": rid, "usage": usage},
            }
        )
        sse(self, events)


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
(HERE / "port").write_text(str(server.server_address[1]))
server.serve_forever()
