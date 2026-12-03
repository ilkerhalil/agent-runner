"""MCP geçidi: şema onayı, drift reddi, araç proxy'si.

Testler gerçek bir alt süreçle konuşur (`tests/mcp_server.py`) — protokol taklidi
değil, satır bazlı JSON-RPC'nin kendisi.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from agent_registry_sdk.signers import HmacSigner

from agent_runner import AgentRunner, FakeModel, ModelResponse, RunContext, Usage
from agent_runner.errors import ToolDriftDetected
from agent_runner.mcp import (
    HttpTransport,
    McpGateway,
    McpLock,
    McpSession,
    McpTool,
    StdioTransport,
    canonical_schema,
    verify_lock,
)
from agent_runner.model import ToolCall
from tests.conftest import make_runtime
from tests.fake_registry import GRANT_KEY, FakeRegistry, make_manifest

SERVER = Path(__file__).resolve().parent / "mcp_server.py"


def session(*, drift: bool = False) -> McpSession:
    transport = StdioTransport(
        [sys.executable, str(SERVER)],
        env={"FAKE_MCP_DRIFT": "1"} if drift else {},
    )
    return McpSession(transport, client_name="agent-runner-tests")


def approved_lock(scopes: dict[str, list[str]] | None = None) -> McpLock:
    probe = session()
    try:
        probe.initialize()
        tools = probe.list_tools()
    finally:
        probe.close()
    return McpLock.from_tools(
        server="kb",
        fingerprint=probe.fingerprint,
        tools=tools,
        scopes=scopes or {"kb.search": ["kb:read"], "crm.lookup": ["claims:read"]},
    )


def test_lock_roundtrip_and_approvals(tmp_path: Any) -> None:
    lock = approved_lock()
    path = tmp_path / "mcp.lock.json"
    lock.write(path)

    loaded = McpLock.load(path)
    approvals = loaded.approvals("kb")
    assert set(approvals) == {"kb.search", "crm.lookup"}
    assert approvals["kb.search"].required_scopes == ("kb:read",)
    assert approvals["kb.search"].schema_hash.startswith("sha256:")
    assert loaded.fingerprint("kb") == lock.fingerprint("kb")


def test_schema_hash_is_order_independent() -> None:
    first = canonical_schema(
        "kb.search", "Search", {"properties": {"a": {}, "b": {}}, "type": "object"}
    )
    second = canonical_schema(
        "kb.search", "Search", {"type": "object", "properties": {"b": {}, "a": {}}}
    )
    assert first == second


def test_gateway_builds_a_registry_from_the_approved_lock() -> None:
    gateway = McpGateway.connect(server="kb", session=session(), lock=approved_lock())
    try:
        registry = gateway.registry()
        assert registry.names() == ["crm.lookup", "kb.search"]
        result = registry.get("kb.search").handler({"q": "claim 42"})
        assert result["served_by"] == "fake-mcp"
        assert result["args"] == {"q": "claim 42"}
    finally:
        gateway.close()


def test_drifted_schema_is_refused_before_any_call() -> None:
    with pytest.raises(ToolDriftDetected) as excinfo:
        McpGateway.connect(server="kb", session=session(drift=True), lock=approved_lock())

    assert "drifted" in str(excinfo.value)
    assert "kb.search" in str(excinfo.value)


def test_tool_removed_after_approval_is_drift() -> None:
    lock = approved_lock()
    entry = lock.servers["kb"]["tools"]
    entry["retired.tool"] = {"schema_hash": "sha256:" + "0" * 64, "required_scopes": []}

    with pytest.raises(ToolDriftDetected) as excinfo:
        McpGateway.connect(server="kb", session=session(), lock=lock)
    assert "removed approved tools" in str(excinfo.value)


def test_server_without_an_approved_entry_is_refused() -> None:
    with pytest.raises(ToolDriftDetected) as excinfo:
        verify_lock(approved_lock(), server="other", live=[], fingerprint="stdio:x")
    assert "no approved lock entry" in str(excinfo.value)


def test_tools_outside_the_lock_never_reach_the_registry() -> None:
    lock = approved_lock()
    del lock.servers["kb"]["tools"]["crm.lookup"]

    gateway = McpGateway.connect(server="kb", session=session(), lock=lock)
    try:
        assert gateway.registry().names() == ["kb.search"]
        assert gateway.registry().get("crm.lookup") is None
    finally:
        gateway.close()


def test_runner_executes_a_tool_through_the_gateway(
    registry: FakeRegistry, tmp_path: Any, tool_calls: Any
) -> None:
    runtime = make_runtime(registry, tmp_path)
    gateway = McpGateway.connect(server="kb", session=session(), lock=approved_lock())
    try:
        model = FakeModel(
            [
                ModelResponse(
                    tool_calls=(ToolCall(name="kb.search", args={"q": "claim"}),),
                    usage=Usage(50, 10),
                ),
                ModelResponse(text="routed", usage=Usage(40, 10)),
            ]
        )
        runner = AgentRunner(
            runtime=runtime,
            tools=gateway.registry(),
            model=model,
            grant_verifier=HmacSigner(GRANT_KEY),
        )

        def handler(ctx: RunContext) -> str:
            first = ctx.complete([{"role": "user", "content": "triage"}])
            for call in first.tool_calls:
                ctx.call_tool(call.name, call.args)
            return ctx.complete(ctx.messages).text or ""

        result = runner.run("claim-triage", handler)
        assert result.output == "routed"
        assert result.tool_calls == 1
        tool_span = next(s for s in runner.telemetry.spans if s.name == "tool.call")
        assert tool_span.attributes["tool.name"] == "kb.search"
    finally:
        gateway.close()


def test_http_transport_speaks_json_rpc() -> None:
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            length = int(self.headers.get("Content-Length") or 0)
            message = json.loads(self.rfile.read(length))
            if message["method"] == "initialize":
                result: dict[str, Any] = {"protocolVersion": "2025-06-18", "capabilities": {}}
            elif message["method"] == "tools/list":
                result = {"tools": [{"name": "kb.search", "inputSchema": {"type": "object"}}]}
            else:
                result = {"content": [{"type": "text", "text": "ok"}]}
            raw = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    http_session = McpSession(HttpTransport(f"http://{host}:{port}/mcp"))
    try:
        http_session.initialize()
        tools = http_session.list_tools()
        assert [tool.name for tool in tools] == ["kb.search"]
        assert http_session.call_tool("kb.search", {"q": "x"}) == "ok"
        assert http_session.fingerprint.startswith("http:")
    finally:
        http_session.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_manifest_tool_absent_from_the_lock_is_denied(
    registry: FakeRegistry, tmp_path: Any
) -> None:
    """Manifest crm.lookup diyor ama kilit onaylamamış: runner reddetmeli."""
    lock = approved_lock()
    del lock.servers["kb"]["tools"]["crm.lookup"]
    runtime = make_runtime(registry, tmp_path)
    gateway = McpGateway.connect(server="kb", session=session(), lock=lock)
    try:
        runner = AgentRunner(
            runtime=runtime,
            tools=gateway.registry(),
            model=FakeModel([ModelResponse(text="no tool", usage=Usage(5, 5))]),
            grant_verifier=HmacSigner(GRANT_KEY),
        )
        with pytest.raises(Exception, match="not registered"):
            runner.run("claim-triage", lambda ctx: ctx.call_tool("crm.lookup", {"id": "42"}))
    finally:
        gateway.close()


def test_tool_hash_changes_when_description_changes() -> None:
    a = McpTool(name="kb.search", description="Search", input_schema={"type": "object"})
    b = McpTool(name="kb.search", description="Search everything", input_schema={"type": "object"})
    assert a.schema_hash != b.schema_hash


def test_manifest_helper_is_stable_for_the_fixture() -> None:
    assert make_manifest().tools == ["kb.search", "crm.lookup"]
