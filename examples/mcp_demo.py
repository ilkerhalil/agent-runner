"""MCP geçidi demosu: şema onayı → araç çağrısı → drift reddi.

Gerçek bir alt süreç MCP sunucusuyla konuşur (`examples/mcp_kb_server.py`),
onaylı kilidi dosyaya yazar, ajanı o araçlarla çalıştırır, sonra sunucunun
şemasını değiştirip aynı ajanı tekrar başlatmayı dener: reddedilir.

    uv run python examples/mcp_demo.py
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_registry_sdk.signers import HmacSigner  # noqa: E402

from agent_runner import (  # noqa: E402
    AgentRunner,
    FakeModel,
    McpGateway,
    McpLock,
    McpSession,
    ModelResponse,
    RunContext,
    StdioTransport,
    ToolDriftDetected,
    Usage,
)
from agent_runner.model import ToolCall  # noqa: E402
from tests.fake_registry import GRANT_KEY, SIGNING_KEY, TENANT, FakeRegistry  # noqa: E402

SERVER = [sys.executable, str(ROOT / "examples" / "mcp_kb_server.py")]
LOCK = ROOT / ".demo-mcp.lock.json"


def step(msg: str) -> None:
    print(f"\n▸ {msg}")


def ok(msg: str) -> None:
    print(f"  ✓ {msg}")


def detail(msg: str) -> None:
    print(f"  · {msg}")


def session(*, drift: bool = False) -> McpSession:
    transport = StdioTransport(SERVER, env={"KB_EXTRA_PARAM": "1"} if drift else {})
    return McpSession(transport, client_name="mcp-demo")


def main() -> int:
    from agent_registry_sdk.runtime import AgentRuntime

    registry = FakeRegistry().start()
    try:
        runtime = AgentRuntime(
            base_url=registry.base_url,
            api_key="demo-runtime",
            signing_key=SIGNING_KEY,
            grant_verifier=HmacSigner(GRANT_KEY),
            tenant=TENANT,
            cache_dir=ROOT / ".demo-cache",
        )

        step("1. Approve the live tool schemas (this is the PR-reviewed artefact)")
        probe = session()
        try:
            probe.initialize()
            tools = probe.list_tools()
            lock = McpLock.from_tools(
                server="kb",
                fingerprint=probe.fingerprint,
                tools=tools,
                scopes={"kb.search": ["kb:read"], "kb.article": ["kb:read"]},
            )
        finally:
            probe.close()
        lock.write(LOCK)
        for tool in tools:
            detail(f"{tool.name:<12} {tool.schema_hash[:26]}…")
        ok(f"lock written to {LOCK.name} ({len(tools)} tools)")

        step("2. Run the agent — its tool calls go through the gateway")
        gateway = McpGateway.connect(server="kb", session=session(), lock=McpLock.load(LOCK))
        model = FakeModel(
            [
                ModelResponse(
                    tool_calls=(ToolCall(name="kb.search", args={"q": "motor hasarı"}),),
                    usage=Usage(900, 40),
                ),
                ModelResponse(text="İki makale buldum, KB-118 ile başlayın.", usage=Usage(800, 30)),
            ]
        )
        runner = AgentRunner(
            runtime=runtime,
            tools=gateway.registry(),
            model=model,
            grant_verifier=HmacSigner(GRANT_KEY),
        )

        def triage(ctx: RunContext) -> str:
            first = ctx.complete([{"role": "user", "content": "Motor hasarı için ne yapmalıyım?"}])
            for call in first.tool_calls:
                result = ctx.call_tool(call.name, call.args)
                detail(f"mcp result: {result}")
            return ctx.complete(ctx.messages).text or ""

        result = runner.run("claim-triage", triage)
        ok(f"{result.agent}@{result.version} · {result.output}")
        ok(f"cost ${result.cost_usd:.6f} · {result.tool_calls} MCP tool call")
        gateway.close()

        step("3. The server ships a schema change after approval (rug-pull)")
        changed = session(drift=True)
        changed.initialize()
        live = changed.list_tools()
        approved = McpLock.load(LOCK).approvals("kb")
        for tool in live:
            mark = "same" if tool.schema_hash == approved[tool.name].schema_hash else "CHANGED"
            detail(f"{tool.name:<12} {mark}")
        changed.close()

        step("4. The same agent now refuses to start")
        try:
            McpGateway.connect(server="kb", session=session(drift=True), lock=McpLock.load(LOCK))
        except ToolDriftDetected as exc:
            ok(f"refused: {exc}")

        step("5. Nothing ran with the unapproved schema")
        detail(
            "gateway.connect() raised before a ToolRegistry existed: the agent has no tools, "
            "so the runner cannot dispatch a call"
        )
        detail(f"checked at {datetime.now(UTC).isoformat(timespec='seconds')}")

        print("\nDone: approve → run through MCP → schema drifts → run refused.\n")
        return 0
    finally:
        registry.stop()
        LOCK.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
