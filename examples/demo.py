"""Bir dakikalık kanıt: manifestte yazan dört alan çalışma anında zorlanıyor.

Veritabanı yok, API anahtarı yok, ağ yok (sahte registry 127.0.0.1'de dinliyor).
Registry'nin imza biçimi ve grant gövdesi birebir aynı — sadece arkasında Postgres
olmadığı için her koşuda temiz başlıyor.

    uv run python examples/demo.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_registry_sdk.signers import HmacSigner  # noqa: E402

from agent_runner import (  # noqa: E402
    AgentRunner,
    BudgetExceeded,
    FakeModel,
    ModelResponse,
    RunContext,
    Telemetry,
    ToolNotAllowed,
    ToolRegistry,
    ToolSpec,
    Usage,
)
from agent_runner.model import ToolCall  # noqa: E402
from tests.fake_registry import GRANT_KEY, SIGNING_KEY, TENANT, FakeRegistry  # noqa: E402


def step(msg: str) -> None:
    print(f"\n▸ {msg}")


def ok(msg: str) -> None:
    print(f"  ✓ {msg}")


def detail(msg: str) -> None:
    print(f"  · {msg}")


def build_runtime(fake: FakeRegistry, cache_dir: Path):
    from agent_registry_sdk.runtime import AgentRuntime

    return AgentRuntime(
        base_url=fake.base_url,
        api_key="demo-runtime",
        signing_key=SIGNING_KEY,
        grant_verifier=HmacSigner(GRANT_KEY),
        tenant=TENANT,
        cache_dir=cache_dir,
    )


def build_tools(seen: list[str]) -> ToolRegistry:
    def record(name: str):
        def handler(args: dict) -> dict:
            seen.append(name)
            return {"tool": name, "args": args, "ok": True}

        return handler

    return ToolRegistry(
        [
            ToolSpec(
                name="kb.search",
                handler=record("kb.search"),
                required_scopes=("kb:read",),
                description="Search the knowledge base",
            ),
            ToolSpec(
                name="crm.lookup",
                handler=record("crm.lookup"),
                required_scopes=("claims:read",),
                description="Read a claim",
            ),
            ToolSpec(
                name="crm.delete",
                handler=record("crm.delete"),
                required_scopes=("claims:write",),
                description="Delete a claim (not granted to this agent)",
            ),
        ]
    )


def main() -> int:
    cache_dir = ROOT / ".demo-cache"
    seen: list[str] = []
    tools = build_tools(seen)
    registry = FakeRegistry().start()
    try:
        runtime = build_runtime(registry, cache_dir)

        step("1. Signed resolve — the runtime does not trust the registry blindly")
        agent = runtime.resolve("claim-triage")
        ok(f"{agent.agent}@{agent.version} · {agent.manifest_hash[:28]}…")
        detail(
            f"scopes {', '.join(agent.manifest_obj.data_scopes)} · "
            f"tools {', '.join(agent.manifest_obj.tools)}"
        )

        step("2. The model is only ever offered the manifest's tools")
        spans: list[dict] = []
        model = FakeModel(
            [
                ModelResponse(
                    tool_calls=(ToolCall(name="kb.search", args={"q": "claim 42"}),),
                    usage=Usage(1200, 40),
                ),
                ModelResponse(text="Routed CLM-42 to the motor desk.", usage=Usage(900, 30)),
            ]
        )
        runner = AgentRunner(
            runtime=runtime, tools=tools, model=model, telemetry=Telemetry(sink=spans.append)
        )

        def triage(ctx: RunContext) -> str:
            first = ctx.complete([{"role": "user", "content": "Triage CLM-42"}])
            for call in first.tool_calls:
                ctx.call_tool(call.name, call.args)
            return ctx.complete(ctx.messages).text or ""

        result = runner.run("claim-triage", triage, run_id="demo-run-1")
        ok(f"answer: {result.output}")
        detail(f"tools offered to the model: {', '.join(model.calls[0]['tools'])}")
        ok(
            f"cost ${result.cost_usd:.6f} · {result.model_calls} model calls · "
            f"{result.tool_calls} tool call"
        )

        step("3. A tool outside the manifest never reaches its handler")
        try:
            runner.run("claim-triage", lambda ctx: ctx.call_tool("crm.delete", {"id": "42"}))
        except ToolNotAllowed as exc:
            ok(f"refused: {exc}")
        detail(f"handlers executed so far: {', '.join(seen) or 'none'}")

        step("4. The model asking for it is rejected at the response, before dispatch")
        runaway = FakeModel(
            [
                ModelResponse(
                    tool_calls=(ToolCall(name="crm.delete", args={"id": "42"}),),
                    usage=Usage(500, 20),
                )
            ]
        )
        try:
            AgentRunner(runtime=runtime, tools=tools, model=runaway).run(
                "claim-triage",
                lambda ctx: [
                    ctx.call_tool(call.name, call.args)
                    for call in ctx.complete([{"role": "user", "content": "delete 42"}]).tool_calls
                ],
            )
        except ToolNotAllowed as exc:
            ok(f"refused: {exc}")
        detail(f"handlers executed so far: {', '.join(seen) or 'none'}")

        step("5. budget_usd_per_task is measured, not believed")
        spendy = FakeModel(
            [ModelResponse(text=f"step {i}", usage=Usage(300_000, 0)) for i in range(5)]
        )
        try:
            AgentRunner(runtime=runtime, tools=tools, model=spendy).run(
                "claim-triage",
                lambda ctx: [ctx.complete([{"role": "user", "content": "go"}]) for _ in range(5)],
            )
        except BudgetExceeded as exc:
            ok(f"cut after {len(spendy.calls)} calls: {exc}")
        detail("budget $0.05 · fake-small $0.15/1M input tokens · $0.045 per 300k-token call")

        step("6. Every step leaves a span; the run is attested")
        for span in runner.telemetry.spans:
            ok(
                f"{span.name:<11} {span.status:<5} {span.duration_ms:6.1f}ms  "
                f"{', '.join(f'{k}={v}' for k, v in list(span.attributes.items())[:2])}"
            )
        detail(
            f"registry received attestation for: {[a['version'] for a in registry.attestations]}"
        )

        step("7. Registry is down: the signed cache keeps the agent running")
        registry.down = True
        offline = AgentRunner(
            runtime=runtime,
            tools=tools,
            model=FakeModel([ModelResponse(text="cached ok", usage=Usage(10, 5))]),
        ).run("claim-triage", lambda ctx: ctx.complete([]).text)
        ok(
            f"from_cache={offline.from_cache} · {offline.agent}@{offline.version} · "
            f"attested={offline.attested}"
        )
        detail(f"attestation error: {offline.attest_error}")

        print(
            "\nDone: signed resolve → scoped tools → metered budget → spans → "
            "attestation → cached fallback.\n"
        )
        return 0
    finally:
        registry.stop()


if __name__ == "__main__":
    raise SystemExit(main())
