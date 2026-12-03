"""Beş kanıt testi + sınır durumları.

Her test, manifestte *yazılı* bir alanın çalışma anında *zorlandığını* gösterir.
Burada kanıtlanmayan bir zorlama, README'ye yazılmaz.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from agent_registry_sdk.signers import HmacSigner

from agent_runner import (
    AgentRunner,
    BudgetExceeded,
    BudgetMeter,
    FakeModel,
    GrantRejected,
    ManifestRejected,
    ModelResponse,
    ModelUnpriced,
    RunContext,
    TaskStalled,
    Telemetry,
    ToolNotAllowed,
    ToolScopeDenied,
    Usage,
)
from agent_runner.model import ToolCall
from tests.conftest import MovableClock, make_runtime
from tests.fake_registry import GRANT_KEY, FakeRegistry, make_manifest


def cheap_model(*responses: ModelResponse, name: str = "fake-small") -> FakeModel:
    return FakeModel(list(responses) or [ModelResponse(text="done", usage=Usage(10, 5))], name=name)


# -- 1. allowlist ------------------------------------------------------------


def test_tool_outside_the_manifest_never_runs_and_is_never_offered(
    registry: FakeRegistry, runtime: Any, tools: Any, tool_calls: Any
) -> None:
    model = cheap_model()
    runner = AgentRunner(runtime=runtime, tools=tools, model=model)

    def handler(ctx: RunContext) -> str:
        ctx.complete([{"role": "user", "content": "delete claim 42"}])
        ctx.call_tool("crm.delete", {"id": "42"})
        return "unreachable"

    with pytest.raises(ToolNotAllowed) as excinfo:
        runner.run("claim-triage", handler)

    assert "not listed in manifest.tools" in str(excinfo.value)
    # Model yalnız izinli araçları gördü; yasak araç handler'ı hiç çağrılmadı.
    assert model.calls[0]["tools"] == ["kb.search", "crm.lookup"]
    assert tool_calls.names == []
    run_span = runner.telemetry.spans[0]
    assert run_span.status == "error"
    assert run_span.attributes["error.code"] == "tool_not_allowed"


def test_model_hallucinating_an_unlisted_tool_is_rejected_at_the_response(
    registry: FakeRegistry, runtime: Any, tools: Any, tool_calls: Any
) -> None:
    model = cheap_model(
        ModelResponse(
            tool_calls=(ToolCall(name="crm.delete", args={"id": "42"}),), usage=Usage(30, 10)
        )
    )
    runner = AgentRunner(runtime=runtime, tools=tools, model=model)

    def handler(ctx: RunContext) -> str:
        response = ctx.complete([{"role": "user", "content": "delete claim 42"}])
        for call in response.tool_calls:
            ctx.call_tool(call.name, call.args)
        return "unreachable"

    with pytest.raises(ToolNotAllowed):
        runner.run("claim-triage", handler)
    assert tool_calls.names == []


# -- 2. grant ----------------------------------------------------------------


def test_expired_grant_stops_the_run_before_the_first_model_call(
    registry: FakeRegistry, tmp_path: Any, tools: Any
) -> None:
    registry.grant_ttl_s = -30
    runtime = make_runtime(registry, tmp_path)
    model = cheap_model()
    runner = AgentRunner(runtime=runtime, tools=tools, model=model)

    with pytest.raises(ManifestRejected) as excinfo:
        runner.run("claim-triage", lambda ctx: ctx.complete([]))

    assert "grant has expired" in str(excinfo.value)
    assert model.calls == []
    assert runner.telemetry.spans == []
    assert registry.attestations == []


def test_grant_dying_mid_task_blocks_the_next_tool_call(
    registry: FakeRegistry, tmp_path: Any, tools: Any, tool_calls: Any
) -> None:
    clock = MovableClock()
    registry.grant_ttl_s = 60
    runtime = make_runtime(registry, tmp_path)
    runner = AgentRunner(runtime=runtime, tools=tools, model=cheap_model(), now=clock)
    executed: list[str] = []

    def handler(ctx: RunContext) -> str:
        ctx.complete([{"role": "user", "content": "look up claim 42"}])
        clock.advance(minutes=5)  # grant 60 saniye ömürlüydü
        ctx.call_tool("kb.search", {"q": "claim 42"})
        executed.append("kb.search")
        return "unreachable"

    with pytest.raises(GrantRejected) as excinfo:
        runner.run("claim-triage", handler)

    assert "grant expired at" in str(excinfo.value)
    assert executed == []
    assert tool_calls.names == []


# -- 3. bütçe ----------------------------------------------------------------


def test_budget_is_metered_and_the_task_is_cut_at_the_limit(
    registry: FakeRegistry, runtime: Any, tools: Any
) -> None:
    # fake-small: 0.15 USD/Mtok girdi → 300k token = $0.045; bütçe $0.05
    registry.manifest = make_manifest(
        model_policy={
            "primary": "fake-small",
            "escalate_to": None,
            "budget_usd_per_task": 0.05,
            "max_latency_p95_ms": 4000,
        }
    )
    runtime.clear_cache("claim-triage")
    model = FakeModel([ModelResponse(text=f"step {i}", usage=Usage(300_000, 0)) for i in range(6)])
    runner = AgentRunner(runtime=runtime, tools=tools, model=model)

    def handler(ctx: RunContext) -> str:
        for _ in range(6):
            ctx.complete([{"role": "user", "content": "keep going"}])
        return "unreachable"

    with pytest.raises(BudgetExceeded) as excinfo:
        runner.run("claim-triage", handler)

    assert "exceeds budget" in str(excinfo.value)
    assert len(model.calls) == 2  # üçüncü çağrıya hiç başlanmadı
    run_span = runner.telemetry.spans[0]
    assert run_span.attributes["budget.calls"] == 2
    assert run_span.attributes["budget.spent_usd"] == pytest.approx(0.09)
    # Görev kesildi ama sürüm yine de bildirildi: "ne çalıştı" sorusu bağımsızdır.
    assert len(registry.attestations) == 1


def test_unpriced_model_fails_closed(registry: FakeRegistry, runtime: Any, tools: Any) -> None:
    runner = AgentRunner(runtime=runtime, tools=tools, model=cheap_model(name="mystery-model"))
    with pytest.raises(ModelUnpriced):
        runner.run("claim-triage", lambda ctx: ctx.complete([]))


def test_stall_guard_cuts_a_task_that_hangs(
    registry: FakeRegistry, runtime: Any, tools: Any
) -> None:
    ticks = {"t": 0.0}
    runner = AgentRunner(
        runtime=runtime,
        tools=tools,
        model=cheap_model(),
        clock=lambda: ticks["t"],
    )

    def handler(ctx: RunContext) -> str:
        ticks["t"] = 60.0  # p95 hedefi 4 sn; tavana 3× pay = 12 sn
        ctx.complete([{"role": "user", "content": "hello"}])
        return "unreachable"

    with pytest.raises(TaskStalled) as excinfo:
        runner.run("claim-triage", handler)
    assert "stall guard" in str(excinfo.value)


# -- 4. registry kapalı ------------------------------------------------------


def test_registry_outage_runs_from_the_signed_cache_and_expiry_stops_it(
    registry: FakeRegistry, tmp_path: Any, tools: Any
) -> None:
    runtime = make_runtime(registry, tmp_path)
    runner = AgentRunner(runtime=runtime, tools=tools, model=cheap_model())

    online = runner.run("claim-triage", lambda ctx: "ok")
    assert online.from_cache is False

    registry.down = True
    offline_runner = AgentRunner(runtime=runtime, tools=tools, model=cheap_model())
    offline = offline_runner.run("claim-triage", lambda ctx: "ok")
    assert offline.from_cache is True
    assert offline.version == "2.3.1"

    # Önbellekteki kopyayı imzası geçerli ama süresi dolmuş bir zarfla değiştir.
    cache_file = runtime._cache_path("claim-triage", "prod", "default")
    cache_file.write_text(json.dumps(registry.envelope(manifest_ttl_s=-60)), encoding="utf-8")

    model = cheap_model()
    expired_runner = AgentRunner(runtime=runtime, tools=tools, model=model)
    with pytest.raises(ManifestRejected) as excinfo:
        expired_runner.run("claim-triage", lambda ctx: "never")
    assert "manifest has expired" in str(excinfo.value)
    assert model.calls == []


def test_tampered_manifest_in_the_envelope_is_rejected(
    registry: FakeRegistry, runtime: Any, tools: Any
) -> None:
    original = registry.envelope

    def tampered() -> dict:
        payload = original()
        payload["manifest"]["data_scopes"] = ["payroll:read"]
        return payload

    registry.envelope = tampered  # type: ignore[method-assign]
    model = cheap_model()
    runner = AgentRunner(runtime=runtime, tools=tools, model=model)

    with pytest.raises(ManifestRejected) as excinfo:
        runner.run("claim-triage", lambda ctx: "never")
    assert "manifest hash does not match" in str(excinfo.value)
    assert model.calls == []


# -- 5. span + attestation ---------------------------------------------------


def test_every_step_emits_a_span_and_the_run_is_attested(
    registry: FakeRegistry, runtime: Any, tools: Any, tool_calls: Any
) -> None:
    spans: list[dict] = []
    model = cheap_model(
        ModelResponse(
            tool_calls=(ToolCall(name="kb.search", args={"q": "claim"}),), usage=Usage(100, 20)
        ),
        ModelResponse(text="routed to desk 3", usage=Usage(200, 10)),
    )
    runner = AgentRunner(
        runtime=runtime, tools=tools, model=model, telemetry=Telemetry(sink=spans.append)
    )

    def handler(ctx: RunContext) -> str:
        first = ctx.complete([{"role": "user", "content": "triage claim 42"}])
        for call in first.tool_calls:
            ctx.call_tool(call.name, call.args)
        second = ctx.complete(ctx.messages)
        return second.text or ""

    result = runner.run("claim-triage", handler, run_id="run-abc")

    assert [span.name for span in runner.telemetry.spans] == [
        "agent.run",
        "model.call",
        "tool.call",
        "model.call",
    ]
    # Sink akış sırasıdır: alt span'lar kapanınca akar, kök en son gelir.
    assert sorted(span["name"] for span in spans) == sorted(s.name for s in runner.telemetry.spans)
    assert spans[-1]["name"] == "agent.run"

    run_span = runner.telemetry.spans[0]
    assert run_span.status == "ok"
    assert run_span.attributes["agent.version"] == "2.3.1"
    assert run_span.attributes["agent.manifest_hash"].startswith("sha256:")
    assert run_span.attributes["grant.scopes"] == ["claims:read", "kb:read"]
    assert run_span.attributes["tool.calls"] == 1
    assert run_span.attributes["budget.calls"] == 2
    assert run_span.duration_ms > 0

    model_span = runner.telemetry.spans[1]
    assert model_span.attributes["gen_ai.usage.prompt_tokens"] == 100
    assert model_span.attributes["sla.p95_target_ms"] == 4000
    assert model_span.attributes["budget.cost_usd"] > 0

    assert result.output == "routed to desk 3"
    assert result.tool_calls == 1
    assert result.model_calls == 2
    assert result.attested is True

    assert len(registry.attestations) == 1
    attestation = registry.attestations[0]
    assert attestation["run_id"] == "run-abc"
    assert attestation["version"] == "2.3.1"
    assert attestation["manifest_hash"] == result.manifest_hash
    assert attestation["env"] == "prod"
    assert attestation["region"] == "default"


def test_attestation_outage_does_not_hide_the_result(
    registry: FakeRegistry, runtime: Any, tools: Any
) -> None:
    def handler(ctx: RunContext) -> str:
        registry.down = True  # görev bitti, registry düştü
        return "done anyway"

    result = AgentRunner(runtime=runtime, tools=tools, model=cheap_model()).run(
        "claim-triage", handler
    )
    assert result.output == "done anyway"
    assert result.attested is False
    assert result.attest_error is not None


# -- kapsam ------------------------------------------------------------------


def test_tool_scope_the_grant_lacks_is_denied(
    registry: FakeRegistry, runtime: Any, tool_calls: Any
) -> None:
    from agent_runner import ToolRegistry, ToolSpec

    tools = ToolRegistry(
        [
            ToolSpec(
                name="billing.refund",
                handler=tool_calls.record("billing.refund"),
                required_scopes=("billing:write",),
            )
        ]
    )
    runtime.clear_cache("claim-triage")
    with pytest.raises(ToolNotAllowed):
        # manifest tools listesinde billing.refund yok: model görmeden reddedilir
        AgentRunner(runtime=runtime, tools=tools, model=cheap_model()).run(
            "claim-triage", lambda ctx: ctx.call_tool("billing.refund", {})
        )

    # Şimdi aracı manifeste koy ama kapsamı data_scopes'a koyma: runner reddetmeli.
    registry.manifest = make_manifest(
        tools=["kb.search", "crm.lookup", "billing.refund"],
        data_scopes=["claims:read", "kb:read"],
    )
    runtime.clear_cache("claim-triage")
    with pytest.raises(ToolScopeDenied) as excinfo:
        AgentRunner(runtime=runtime, tools=tools, model=cheap_model()).run(
            "claim-triage", lambda ctx: ctx.call_tool("billing.refund", {})
        )
    assert "needs scopes the grant lacks" in str(excinfo.value)
    assert tool_calls.names == []


def test_grant_signature_is_reverified_on_every_tool_call(
    registry: FakeRegistry, runtime: Any, tools: Any
) -> None:
    model = cheap_model(
        ModelResponse(
            tool_calls=(ToolCall(name="kb.search", args={"q": "claim"}),), usage=Usage(10, 5)
        ),
        ModelResponse(text="ok", usage=Usage(10, 5)),
    )
    runner = AgentRunner(
        runtime=runtime,
        tools=tools,
        model=model,
        grant_verifier=HmacSigner(GRANT_KEY),
    )

    def handler(ctx: RunContext) -> str:
        first = ctx.complete([{"role": "user", "content": "triage"}])
        for call in first.tool_calls:
            ctx.call_tool(call.name, call.args)
        return "done"

    runner.run("claim-triage", handler)
    tool_span = next(s for s in runner.telemetry.spans if s.name == "tool.call")
    assert tool_span.attributes["grant.signature_per_call"] is True


def test_forged_grant_token_is_rejected_at_dispatch(
    registry: FakeRegistry, runtime: Any, tools: Any, tool_calls: Any
) -> None:
    """İmza resolve'ta değil, çağrı anında da doğrulanır: sahte token iş görmez."""
    from datetime import UTC, datetime, timedelta

    from agent_registry_sdk.grants import issue_grant
    from agent_registry_sdk.signers import HmacSigner

    forged = issue_grant(
        signer=HmacSigner("attacker-key"),
        agent="claim-triage",
        tenant="acme",
        version="2.3.1",
        env="prod",
        scopes=["claims:read", "kb:read"],
        audience=["kb.search", "crm.lookup"],
        expires_at=datetime.now(UTC) + timedelta(seconds=60),
    )
    ctx = RunContext(
        run_id="forged",
        agent="claim-triage",
        tenant="acme",
        version="2.3.1",
        env="prod",
        manifest=make_manifest(),
        grant={"scopes": ["claims:read", "kb:read"], "expires_at": forged["expires_at"]},
        model=cheap_model(),
        tools=tools,
        budget=BudgetMeter(1.0, model="fake-small"),
        telemetry=Telemetry(),
        grant_token=forged["token"],
        grant_verifier=HmacSigner(GRANT_KEY),
    )

    with pytest.raises(GrantRejected) as excinfo:
        ctx.call_tool("kb.search", {"q": "x"})
    assert "grant signature rejected" in str(excinfo.value)
    assert tool_calls.names == []


def test_manifest_without_grant_is_refused(
    registry: FakeRegistry, runtime: Any, tools: Any
) -> None:
    original = registry.envelope

    def no_grant() -> dict:
        payload = original()
        payload.pop("grant")
        return payload

    registry.envelope = no_grant  # type: ignore[method-assign]
    with pytest.raises(GrantRejected) as excinfo:
        AgentRunner(runtime=runtime, tools=tools, model=cheap_model()).run(
            "claim-triage", lambda ctx: "never"
        )
    assert "carries no grant" in str(excinfo.value)


def test_run_result_reports_the_resolved_identity(
    registry: FakeRegistry, runtime: Any, tools: Any
) -> None:
    result = AgentRunner(runtime=runtime, tools=tools, model=cheap_model()).run(
        "claim-triage", lambda ctx: "ok"
    )
    assert result.tenant == "acme"
    assert result.env == "prod"
    assert result.region == "default"
    assert result.scopes == ("claims:read", "kb:read")
    assert result.manifest_hash.startswith("sha256:")
    # Handler model çağırmadı: ölçülen maliyet gerçekten sıfır olmalı.
    assert result.cost_usd == 0.0
    assert result.model_calls == 0
    assert datetime.fromisoformat(registry.envelope()["expires_at"]) > datetime.now(
        UTC
    ) - timedelta(seconds=1)
