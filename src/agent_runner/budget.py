"""Bütçe ve takılma nöbetçisi.

`budget_usd_per_task` manifestte bir *beyan*; burada *ölçü* olur. Her model
çağrısından sonra harcama birikir, sınırı geçen çağrı görevi keser — bir sonraki
çağrıya hiç başlanmaz.

`max_latency_p95_ms` bir p95 hedefidir ve tek çağrıyla ölçülemez; onu tek çağrı
limitine çevirmek yalan olurdu. Bu yüzden p95 ayrı bir işaret olarak span'a
yazılır, ama kesme kararı `p95 * stall_factor` (varsayılan 3) eşiğini aşan
gerçek bir takılma için verilir.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from .errors import BudgetExceeded, TaskStalled
from .model import Usage
from .pricing import cost_usd


class BudgetMeter:
    def __init__(
        self,
        limit_usd: float,
        *,
        model: str,
        prices: dict[str, tuple[float, float]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        stall_timeout_s: float | None = None,
        max_latency_p95_ms: float | None = None,
    ) -> None:
        self.limit_usd = limit_usd
        self.model = model
        self.spent_usd = 0.0
        self.calls = 0
        self._prices = prices
        self._clock = clock
        self._started = clock()
        self._last_touch = self._started
        self._stall_timeout_s = stall_timeout_s
        self.max_latency_p95_ms = max_latency_p95_ms

    def charge(self, usage: Usage) -> float:
        """Kullanımı faturalandırır; sınır aşıldıysa görevi keser."""
        cost = cost_usd(self.model, usage, self._prices)
        self.spent_usd += cost
        self.calls += 1
        self._last_touch = self._clock()
        if self.spent_usd > self.limit_usd:
            raise BudgetExceeded(
                f"task cost ${self.spent_usd:.6f} exceeds budget ${self.limit_usd:.6f}"
            )
        return cost

    def assert_can_start(self) -> None:
        if self.spent_usd >= self.limit_usd:
            raise BudgetExceeded(
                f"budget ${self.limit_usd:.6f} is already spent; refusing another model call"
            )

    def check_stall(self) -> None:
        if self._stall_timeout_s is None:
            return
        elapsed = self._clock() - self._started
        if elapsed > self._stall_timeout_s:
            raise TaskStalled(
                f"task exceeded stall guard of {self._stall_timeout_s:.1f}s "
                f"(p95 target {self.max_latency_p95_ms}ms × headroom)"
            )

    @property
    def elapsed_ms(self) -> float:
        return (self._clock() - self._started) * 1000
