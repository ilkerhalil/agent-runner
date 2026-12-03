from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from agent_registry_sdk.runtime import AgentRuntime
from agent_registry_sdk.signers import HmacSigner

from agent_runner import ToolRegistry, ToolSpec
from tests.fake_registry import GRANT_KEY, SIGNING_KEY, TENANT, FakeRegistry


@pytest.fixture
def registry() -> Iterator[FakeRegistry]:
    server = FakeRegistry().start()
    try:
        yield server
    finally:
        server.stop()


def make_runtime(fake: FakeRegistry, cache_dir: Path, **kwargs: Any) -> AgentRuntime:
    params: dict[str, Any] = {
        "base_url": fake.base_url,
        "api_key": "runtime-key",
        "signing_key": SIGNING_KEY,
        "grant_verifier": HmacSigner(GRANT_KEY),
        "tenant": TENANT,
        "cache_dir": cache_dir,
        "timeout": 2.0,
    }
    params.update(kwargs)
    return AgentRuntime(**params)


@pytest.fixture
def runtime(registry: FakeRegistry, tmp_path: Path) -> AgentRuntime:
    return make_runtime(registry, tmp_path)


class ToolCalls:
    """Handler'ın gerçekten çağırıp çağırmadığını sayan kanca."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def record(self, name: str) -> Any:
        def handler(args: dict) -> dict:
            self.calls.append((name, args))
            return {"ok": True, "tool": name, "args": args}

        return handler

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


@pytest.fixture
def tool_calls() -> ToolCalls:
    return ToolCalls()


@pytest.fixture
def tools(tool_calls: ToolCalls) -> ToolRegistry:
    return ToolRegistry(
        [
            ToolSpec(
                name="kb.search",
                handler=tool_calls.record("kb.search"),
                required_scopes=("kb:read",),
                description="Search the knowledge base",
            ),
            ToolSpec(
                name="crm.lookup",
                handler=tool_calls.record("crm.lookup"),
                required_scopes=("claims:read",),
                description="Look up a claim",
            ),
            ToolSpec(
                name="crm.delete",
                handler=tool_calls.record("crm.delete"),
                required_scopes=("claims:write",),
                description="Delete a claim (never granted to this agent)",
            ),
        ]
    )


class MovableClock:
    """Görev ortasında zamanı ilerletmek için: grant ölmesi ve takılma testleri."""

    def __init__(self, now: datetime | None = None) -> None:
        self.now = now or datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: Any) -> None:
        self.now = self.now + timedelta(**kwargs)
