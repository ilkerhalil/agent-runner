"""OTel köprüsü: span'lar dışa aktarılabiliyor ve run_id taşınıyor."""

from __future__ import annotations

from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from docket_runner.otel import otel_sink


def test_span_reaches_an_otel_exporter() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)

    sink: Any = otel_sink(service_name="docket-runner-test")
    sink(
        {
            "name": "tool.call",
            "run_id": "run-123",
            "status": "error",
            "error": "ToolNotAllowed: nope",
            "duration_ms": 12.5,
            "attributes": {"tool.name": "kb.search", "grant.scopes": ["kb:read"]},
        }
    )

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    span = spans[0]
    assert span.name == "tool.call"
    assert span.attributes["runner.run_id"] == "run-123"
    assert span.attributes["runner.tool.name"] == "kb.search"
    assert span.attributes["runner.grant.scopes"] == ("kb:read",)
    assert span.attributes["runner.error"] == "ToolNotAllowed: nope"
    assert span.status.status_code is trace.StatusCode.ERROR
