"""Span'lar — çalıştırmanın kanıtı.

Registry "hangi sürüm çalıştı" sorusunu attestation ile cevaplar; "ne oldu"
sorusunu cevaplamaz. Cevaplamak zorunda da değil: o veri yüksek hacimlidir ve
denetim defterine değil izleme hattına aittir.

Bu modül tek bir yerde toplar: her model çağrısı, her araç çağrısı, her çalıştırma
tek bir span üretir; span'lar JSON'a çevrilebilir (OTLP/JSONL hattına verilebilir).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Span:
    name: str
    run_id: str
    attributes: dict[str, Any] = field(default_factory=dict)
    start: float = field(default_factory=time.time)
    end: float | None = None
    status: str = "unset"
    error: str | None = None

    @property
    def duration_ms(self) -> float:
        return ((self.end or time.time()) - self.start) * 1000

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "run_id": self.run_id,
            "status": self.status,
            "error": self.error,
            "duration_ms": round(self.duration_ms, 2),
            **self.attributes,
        }


class Telemetry:
    """Span toplayıcı. `sink` verilirse her span bittiğinde dışarı akıtılır."""

    def __init__(self, sink: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.spans: list[Span] = []
        self._sink = sink

    def names(self) -> list[str]:
        return [span.name for span in self.spans]

    @contextmanager
    def span(self, name: str, run_id: str, **attributes: Any) -> Iterator[Span]:
        span = Span(name=name, run_id=run_id, attributes=dict(attributes), status="ok")
        self.spans.append(span)
        try:
            yield span
        except BaseException as exc:  # noqa: BLE001 - her iptal span'a yazılmalı
            span.status = "error"
            span.error = f"{type(exc).__name__}: {exc}"
            span.attributes.setdefault("error.code", getattr(exc, "code", type(exc).__name__))
            raise
        finally:
            span.end = time.time()
            if self._sink is not None:
                self._sink(span.to_dict())
