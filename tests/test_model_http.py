"""OpenAI uyumlu yerel uç: gerçek HTTP üzerinden ayrıştırma.

Runner'ın bütçeyi ölçebilmesi `usage` alanına bağlı; bu test o sözleşmeyi
(llama.cpp / vLLM yanıt biçimi) sabitler.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from docket_runner import OpenAICompatModel, Usage


@pytest.fixture
def completion_server() -> Iterator[dict[str, Any]]:
    captured: dict[str, Any] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            length = int(self.headers.get("Content-Length") or 0)
            captured["path"] = self.path
            captured["body"] = json.loads(self.rfile.read(length))
            payload = {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "kb.search",
                                        "arguments": '{"q": "claim 42"}',
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 1234, "completion_tokens": 56},
            }
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    captured["base_url"] = f"http://{host}:{port}"
    try:
        yield captured
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_local_endpoint_is_reduced_to_text_tool_calls_and_usage(
    completion_server: dict[str, Any],
) -> None:
    model = OpenAICompatModel(completion_server["base_url"], model="local-8b")

    response = model.complete(
        [{"role": "user", "content": "triage claim 42"}],
        [{"name": "kb.search", "description": "Search", "parameters": {"type": "object"}}],
    )

    assert response.usage == Usage(prompt_tokens=1234, completion_tokens=56)
    assert response.tool_calls[0].name == "kb.search"
    assert response.tool_calls[0].args == {"q": "claim 42"}
    assert response.latency_ms >= 0

    sent = completion_server["body"]
    assert sent["model"] == "local-8b"
    assert sent["stream"] is False
    assert sent["tools"][0]["function"]["name"] == "kb.search"
    assert completion_server["path"] == "/v1/chat/completions"
