"""Model istemcisi: tek arayüz, iki uygulama.

`ModelClient` protokolü bilinçli olarak küçük — bir ajan çalıştırıcısının modelden
istediği tek şey tamamlanma ve kullanım bilgisidir. Providır soyutlamaları
(LangChain benzeri) kapsam dışı: runner politikayı zorlar, prompt mimarisi kurmaz.

- `FakeModel`: testler ve demo için senaryolu yanıtlar; ağ yok, kararlı.
- `OpenAICompatModel`: yerel llama.cpp / vLLM `/v1/chat/completions` ucu.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    id: str | None = None


@dataclass(frozen=True)
class ModelResponse:
    text: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = field(default_factory=Usage)
    latency_ms: float = 0.0


class ModelClient(Protocol):
    name: str

    def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> ModelResponse: ...


class FakeModel:
    """Senaryolu model: her çağrıda sıradaki yanıtı döner ve çağrıyı kaydeder."""

    def __init__(self, responses: Sequence[ModelResponse], name: str = "fake-small") -> None:
        self.name = name
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> ModelResponse:
        self.calls.append({"messages": list(messages), "tools": [t["name"] for t in tools]})
        if not self._responses:
            raise AssertionError("FakeModel is out of scripted responses")
        return self._responses.pop(0)


class OpenAICompatModel:
    """Yerel OpenAI uyumlu uç (llama.cpp `--api`, vLLM).

    Araç şemaları OpenAI `tools` biçimine çevrilir. Kullanım bilgisi yanıttan
    okunur; sunucu `usage` döndürmezse token sayısı 0 kalır ve bütçe ölçülemez —
    bu yüzden uç `usage` döndürmeye zorlanır (`stream=false`).
    """

    def __init__(
        self,
        base_url: str,
        model: str | None = None,
        *,
        api_key: str = "",
        timeout: float = 60.0,
        temperature: float = 0.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.name = model or "local-8b"
        self._api_key = api_key
        self._timeout = timeout
        self._temperature = temperature

    def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> ModelResponse:
        body: dict[str, Any] = {
            "model": self.name,
            "messages": list(messages),
            "temperature": self._temperature,
            "stream": False,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool["name"],
                        "description": tool.get("description", ""),
                        "parameters": tool.get("parameters") or {"type": "object"},
                    },
                }
                for tool in tools
            ]
        req = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                **({"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}),
            },
            method="POST",
        )
        started = time.monotonic()
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        latency_ms = (time.monotonic() - started) * 1000

        choice = (payload.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        calls = tuple(
            ToolCall(
                name=(call.get("function") or {}).get("name", ""),
                args=json.loads((call.get("function") or {}).get("arguments") or "{}"),
                id=call.get("id"),
            )
            for call in (message.get("tool_calls") or [])
        )
        raw_usage = payload.get("usage") or {}
        return ModelResponse(
            text=message.get("content"),
            tool_calls=calls,
            usage=Usage(
                prompt_tokens=int(raw_usage.get("prompt_tokens") or 0),
                completion_tokens=int(raw_usage.get("completion_tokens") or 0),
            ),
            latency_ms=latency_ms,
        )
