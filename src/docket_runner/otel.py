"""OpenTelemetry köprüsü (opsiyonel `[otel]` extra'sı).

Runner'ın kendi span modeli bilinçli olarak küçük: isim, nitelik, süre, durum.
Bu modül onları OTel span'ına çevirir; `run_id` her span'a nitelik olarak yazılır,
böylece izleme hattında "bu çalıştırmanın bütün adımları" tek sorguyla bulunur.

Kurulum: `uv sync --extra otel`. Yoksa `Telemetry(sink=...)` ile JSONL'e yazmak
yeterlidir; runner OTel'e bağımlı değildir.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def otel_sink(
    service_name: str = "docket-runner", tracer_name: str = "docket_runner"
) -> Callable[[dict[str, Any]], None]:
    """Bir span sözlüğünü OTel span'ı olarak yayımlayan sink döndürür."""
    from opentelemetry import trace  # noqa: PLC0415 - opsiyonel bağımlılık

    tracer = trace.get_tracer(tracer_name)

    def sink(span: dict[str, Any]) -> None:
        name = str(span.get("name", "span"))
        with tracer.start_as_current_span(name) as otel_span:
            otel_span.set_attribute("service.name", service_name)
            otel_span.set_attribute("runner.span.name", name)
            for key, value in span.items():
                if key in {"name", "attributes", "error"} or value is None:
                    continue
                if isinstance(value, (str, bool, int, float)):
                    otel_span.set_attribute(f"runner.{key}", value)
            for key, value in (span.get("attributes") or {}).items():
                if (
                    isinstance(value, (str, bool, int, float))
                    or isinstance(value, list)
                    and all(isinstance(i, str) for i in value)
                ):
                    otel_span.set_attribute(f"runner.{key}", value)
            if span.get("error"):
                otel_span.set_attribute("runner.error", str(span["error"]))
                otel_span.set_status(trace.Status(trace.StatusCode.ERROR, str(span["error"])))

    return sink
