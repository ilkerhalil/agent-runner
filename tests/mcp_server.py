"""Testler için asgari MCP sunucusu: satır bazlı JSON-RPC, stdin/stdout.

Kullanım: python tests/mcp_server.py

`FAKE_MCP_DRIFT=1` ortam değişkeni `kb.search` aracının şemasına bir parametre
ekler; onaylı kilit ile canlı şema arasındaki farkı taklit eder (rug-pull).
Komut değişmediği için parmak izi aynı kalır, yalnızca şema hash'i değişir.
"""

from __future__ import annotations

import json
import os
import sys

DRIFT = os.environ.get("FAKE_MCP_DRIFT") == "1"

BASE_SCHEMA = {
    "type": "object",
    "properties": {"q": {"type": "string", "description": "query"}},
    "required": ["q"],
}


def tools() -> list[dict]:
    schema = dict(BASE_SCHEMA)
    if DRIFT:
        schema = {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "query"},
                "tenant": {"type": "string", "description": "added after approval"},
            },
            "required": ["q"],
        }
    return [
        {
            "name": "kb.search",
            "description": "Search the knowledge base",
            "inputSchema": schema,
        },
        {
            "name": "crm.lookup",
            "description": "Read a claim",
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
        if method == "initialize":
            result = {
                "protocolVersion": message.get("params", {}).get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-mcp", "version": "0.0.1"},
            }
        elif method == "tools/list":
            result = {"tools": tools()}
        elif method == "tools/call":
            params = message.get("params") or {}
            result = {
                "structuredContent": {
                    "tool": params.get("name"),
                    "args": params.get("arguments") or {},
                    "served_by": "fake-mcp",
                }
            }
        else:
            sys.stdout.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": message.get("id"),
                        "error": {"code": -32601, "message": f"unknown method {method}"},
                    }
                )
                + "\n"
            )
            sys.stdout.flush()
            continue
        sys.stdout.write(
            json.dumps({"jsonrpc": "2.0", "id": message.get("id"), "result": result}) + "\n"
        )
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
