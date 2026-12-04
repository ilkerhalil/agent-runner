"""Model fiyatları — bütçeyi ölçmenin tek yolu.

Fiyatı bilinmeyen model **fail-closed** durur: ölçemediğin bütçeyi zorlayamazsın.
Bu yüzden `cost_usd` sessizce 0 dönmez, `ModelUnpriced` fırlatır.

Yerel modeller (llama.cpp / vLLM) marjinal maliyeti 0'dır; yine de açıkça
kaydedilir, "fiyat yok" ile "bedava" aynı şey değildir.
"""

from __future__ import annotations

from .errors import ModelUnpriced
from .model import Usage

# USD / 1M token: (girdi, çıktı)
PRICES_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "fake-small": (0.15, 0.60),
    "fake-large": (2.50, 10.00),
    "local-8b": (0.0, 0.0),
    "local-70b": (0.0, 0.0),
}


def cost_usd(
    model: str, usage: Usage, prices: dict[str, tuple[float, float]] | None = None
) -> float:
    table = PRICES_USD_PER_MTOK if prices is None else prices
    try:
        prompt_price, completion_price = table[model]
    except KeyError as exc:
        raise ModelUnpriced(
            f"no price for model {model!r}; budgets cannot be enforced without one"
        ) from exc
    return (
        usage.prompt_tokens * prompt_price + usage.completion_tokens * completion_price
    ) / 1_000_000
