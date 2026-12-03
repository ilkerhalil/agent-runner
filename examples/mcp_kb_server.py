"""Demo için küçük bir MCP sunucusu (stdio, satır bazlı JSON-RPC).

`python examples/mcp_kb_server.py` — runner'ın `StdioTransport`'u bunu alt süreç
olarak başlatır. `KB_EXTRA_PARAM=1` şemaya yeni bir parametre ekler: onaylı kilit
ile canlı şema arasındaki farkı (rug-pull) göstermek için.
"""

from __future__ import annotations

import json
import os
import sys

EXTRA = os.environ.get("KB_EXTRA_PARAM") == "1"

PROPERTIES: dict[str, dict[str, str]] = {"q": {"type": "string", "description": "query"}}
if EXTRA:
    PROPERTIES["tenant"] = {"type": "string", "description": "added after approval"}


def tools() -> list[dict]:
    return [
        {
            "name": "kb.search",
            "description": "Search the support knowledge base",
            "inputSchema": {
                "type": "object",
                "properties": PROPERTIES,
                "required": ["q"],
            },
        },
        {
            "name": "kb.article",
            "description": "Fetch one article by id",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
            },
        },
    ]


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = message.get("method")
        params = message.get("params") or {}
        if method == "initialize":
            result = {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "kb-mcp", "version": "1.4.0"},
            }
        elif method == "tools/list":
            result = {"tools": tools()}
        elif method == "tools/call":
            arguments = params.get("arguments") or {}
            name = params.get("name")
            if name == "kb.search":
                payload = {
                    "query": arguments.get("q"),
                    "hits": [
                        {"id": "KB-118", "title": "Motor hasarında ilk adım"},
                        {"id": "KB-204", "title": "Dosya açma kuralları"},
                    ],
                }
            else:
                payload = {"id": arguments.get("id"), "title": "Dosya açma kuralları"}
            result = {"structuredContent": payload}
        else:
            message_out = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "error": {"code": -32601, "message": f"unknown method {method}"},
            }
            print(json.dumps(message_out), flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": message.get("id"), "result": result}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
