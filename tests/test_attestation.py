"""Attestation gövdesi: hangi sürüm + nasıl bitti + ne kadar tuttu."""

from __future__ import annotations

import pytest

from docket_runner import AgentRunner, FakeModel, ModelResponse, Usage
from docket_runner.errors import ToolNotAllowed


def test_successful_run_attests_outcome_ok_with_cost(registry, runtime, tools) -> None:
    runner = AgentRunner(
        runtime=runtime,
        tools=tools,
        model=FakeModel([ModelResponse(text="routed", usage=Usage(1000, 40))]),
    )
    runner.run("claim-triage", lambda ctx: ctx.complete([]).text)

    body = registry.attestations[-1]
    assert body["outcome"] == "ok"
    assert body["error_code"] is None
    assert body["cost_usd"] > 0


def test_failed_run_attests_outcome_error_with_the_error_code(registry, runtime, tools) -> None:
    runner = AgentRunner(
        runtime=runtime,
        tools=tools,
        model=FakeModel([ModelResponse(text="x", usage=Usage(10, 5))]),
    )
    with pytest.raises(ToolNotAllowed):
        runner.run("claim-triage", lambda ctx: ctx.call_tool("crm.delete", {"id": "1"}))

    body = registry.attestations[-1]
    assert body["outcome"] == "error"
    assert body["error_code"] == "tool_not_allowed"
