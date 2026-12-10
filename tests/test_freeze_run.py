"""Dondurma: koşan ajan bir sonraki adımda durur ve bu attestation'a yazılır."""

from __future__ import annotations

from typing import Any

import pytest
from docket import AgentFrozen
from docket_runner import AgentRunner, FakeModel, ModelResponse, RunContext, Usage

from tests.fake_registry import TENANT, FakeRegistry


def _frozen_event(registry: FakeRegistry, frozen: bool = True) -> dict[str, Any]:
    return {
        "id": len(registry.revocations) + 1,
        "tenant": TENANT,
        "name": "claim-triage",
        "frozen": frozen,
        "reason": "drill",
        "actor": "security-bot",
    }


def test_a_freeze_stops_the_run_before_the_next_model_call(
    registry: FakeRegistry, runtime: Any, tools: Any
) -> None:
    runtime.revocation_ttl_seconds = 0.0  # her adımda sor: ölçülen süre TTL'e bağlı kalmasın
    model = FakeModel(
        [ModelResponse(text="done", usage=Usage(10, 5))] * 2, name="fake-small"
    )
    runner = AgentRunner(runtime=runtime, tools=tools, model=model)

    def handler(ctx: RunContext) -> str:
        ctx.complete([{"role": "user", "content": "first"}])
        registry.revocations.append(_frozen_event(registry))  # ajan çalışırken donduruldu
        ctx.complete([{"role": "user", "content": "second"}])
        return "unreachable"

    with pytest.raises(AgentFrozen):
        runner.run("claim-triage", handler)

    # İkinci model çağrısı hiç yapılmadı: dondurma çağrıdan önce yakalandı.
    assert len(model.calls) == 1


def test_a_freeze_before_a_tool_call_prevents_the_handler(
    registry: FakeRegistry, runtime: Any, tools: Any
) -> None:
    runtime.revocation_ttl_seconds = 0.0
    model = FakeModel([ModelResponse(text="done", usage=Usage(10, 5))])
    runner = AgentRunner(runtime=runtime, tools=tools, model=model)

    def handler(ctx: RunContext) -> str:
        registry.revocations.append(_frozen_event(registry))
        ctx.call_tool("kb.search", {"q": "x"})
        return "unreachable"

    with pytest.raises(AgentFrozen):
        runner.run("claim-triage", handler)


def test_the_abort_is_attested_as_aborted_not_as_an_error(
    registry: FakeRegistry, runtime: Any, tools: Any
) -> None:
    runtime.revocation_ttl_seconds = 0.0
    model = FakeModel(
        [ModelResponse(text="done", usage=Usage(10, 5))] * 2, name="fake-small"
    )
    runner = AgentRunner(runtime=runtime, tools=tools, model=model)

    def handler(ctx: RunContext) -> str:
        registry.revocations.append(_frozen_event(registry))
        ctx.complete([{"role": "user", "content": "second"}])
        return "unreachable"

    with pytest.raises(AgentFrozen):
        runner.run("claim-triage", handler)

    assert registry.attestations, "attestation must be written even when the run aborts"
    assert registry.attestations[-1]["outcome"] == "aborted"
    assert registry.attestations[-1]["error_code"] == "agent_frozen"
