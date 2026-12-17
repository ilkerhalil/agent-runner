"""RunContext — model ve araç çağrılarının tek darboğazı.

Ajan kodu bu nesne dışında hiçbir şeye dokunmaz: `ctx.model` ham istemci değil,
bütçe ölçen sarmalayıcıdır; `ctx.tools` kayıt defteri değil, izin denetleyen
dispatcher'dır. Zorlama tek yerde durursa denetlenebilir olur.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from docket.grants import GrantError, verify_grant
from docket.manifest import AgentManifest
from docket.signers import Signer

from .budget import BudgetMeter
from .errors import GrantRejected, SkillUnavailable, ToolNotAllowed, ToolScopeDenied
from .model import ModelClient, ModelResponse
from .skills import SkillLibrary
from .telemetry import Telemetry
from .tools import ToolRegistry


@dataclass
class RunContext:
    run_id: str
    agent: str
    tenant: str
    version: str
    env: str
    manifest: AgentManifest
    grant: dict[str, Any]
    model: ModelClient
    tools: ToolRegistry
    budget: BudgetMeter
    telemetry: Telemetry
    messages: list[dict[str, Any]] = field(default_factory=list)
    task: dict[str, Any] | None = None
    tool_calls: int = 0
    strict_tool_calls: bool = True
    now: Any = field(default=lambda: datetime.now(UTC))
    grant_token: str | None = None
    grant_verifier: Signer | None = None
    # Dondurma kontrolü: her model/araç çağrısından önce sorulur (TTL'li önbellek SDK'da).
    runtime: Any = None
    # Manifestte ilan edilen beceriler; runner çalıştırma öncesi varlığını doğrular.
    skills: SkillLibrary | None = None

    def skill(self, name: str) -> str:
        """İlan edilmiş bir becerinin talimat metni.

        İki kapı: beceri manifestte ilan edilmiş olmalı (kütüphanede olması yetmez — ajan,
        sözleşmesinde yazmayan bir yeteneği kullanamaz) ve kütüphanede bulunmalı.
        """
        if name not in (self.manifest.skills or ()):
            raise SkillUnavailable(f"skill {name!r} is not declared in the manifest")
        if self.skills is None:
            raise SkillUnavailable(f"skill {name!r} cannot be loaded: no skill library")
        return self.skills.get(name).instructions

    @property
    def allowed_tools(self) -> tuple[str, ...]:
        return tuple(self.manifest.tools)

    @property
    def scopes(self) -> tuple[str, ...]:
        return tuple(self.grant.get("scopes") or [])

    # -- model ---------------------------------------------------------------

    def say(self, role: str, content: str) -> None:
        self.messages.append({"role": role, "content": content})

    def _guard_freeze(self) -> None:
        """Ajan dondurulduysa koşu burada biter: her adımda, ağ turu olmadan (TTL'li)."""
        if self.runtime is None:
            return
        self.runtime.assert_not_frozen(self.agent)

    def complete(self, messages: Sequence[dict[str, Any]] | None = None) -> ModelResponse:
        """Bütçeyi ölçen model çağrısı. Sınır aşılırsa görev burada kesilir."""
        self._guard_freeze()
        self.budget.assert_can_start()
        payload = list(messages) if messages is not None else list(self.messages)
        offered = self.tools.model_tools(self.allowed_tools)

        with self.telemetry.span(
            "model.call",
            self.run_id,
            **{
                "model.name": self.model.name,
                "model.tools_offered": len(offered),
                "budget.limit_usd": self.budget.limit_usd,
            },
        ) as span:
            response = self.model.complete(payload, offered)
            if response.text:
                self.messages.append({"role": "assistant", "content": response.text})
            span.attributes.update(
                {
                    "gen_ai.usage.prompt_tokens": response.usage.prompt_tokens,
                    "gen_ai.usage.completion_tokens": response.usage.completion_tokens,
                    "gen_ai.response.latency_ms": round(response.latency_ms, 2),
                    "sla.p95_target_ms": self.manifest.model_policy.max_latency_p95_ms,
                }
            )
            cost = self.budget.charge(response.usage)
            span.attributes["budget.cost_usd"] = round(cost, 8)
            span.attributes["budget.spent_usd"] = round(self.budget.spent_usd, 8)

        if self.strict_tool_calls:
            unlisted = [c.name for c in response.tool_calls if c.name not in self.allowed_tools]
            if unlisted:
                raise ToolNotAllowed(
                    f"model requested tools that are not in the manifest: {sorted(set(unlisted))}"
                )
        self.budget.check_stall()
        return response

    # -- araçlar -------------------------------------------------------------

    def call_tool(self, name: str, args: dict[str, Any] | None = None) -> Any:
        """İzin verilmeyen araç handler'a hiç ulaşmaz."""
        self._guard_freeze()
        if name not in self.allowed_tools:
            raise ToolNotAllowed(f"tool {name!r} is not listed in manifest.tools")
        spec = self.tools.get(name)
        if spec is None:
            raise ToolNotAllowed(f"tool {name!r} is listed in the manifest but not registered")

        # Grant uzun süren bir görevde ölebilir: her çağrıda tazeliği kontrol edilir.
        self._require_live_grant(name)
        missing = sorted(set(spec.required_scopes) - set(self.scopes))
        if missing:
            raise ToolScopeDenied(f"tool {name!r} needs scopes the grant lacks: {missing}")

        with self.telemetry.span(
            "tool.call",
            self.run_id,
            **{"tool.name": name, "grant.signature_per_call": self._verifies_signature},
        ) as span:
            result = spec.handler(args or {})
            span.attributes["tool.result_type"] = type(result).__name__
        self.tool_calls += 1
        self.budget.check_stall()
        return result

    def _require_live_grant(self, audience: str | None = None) -> None:
        raw = self.grant.get("expires_at")
        if not raw:
            raise GrantRejected("grant carries no expiry")
        try:
            expires_at = datetime.fromisoformat(raw)
        except (TypeError, ValueError) as exc:
            raise GrantRejected("grant expiry is invalid") from exc
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= self.now():
            raise GrantRejected(f"grant expired at {expires_at.isoformat()}")

        # İmza her çağrıda yeniden doğrulanır: token görev sırasında değiştirilmiş
        # ya da başka bir ajanın grant'i olabilir. Verifier yoksa bunu sessizce
        # atlamak yerine span'a yazıyoruz (signature_per_call=false).
        verifier = self.grant_verifier
        token = self.grant_token
        if verifier is not None and token is not None:
            try:
                verify_grant(token, verifier, audience=audience)
            except GrantError as exc:
                raise GrantRejected(f"grant signature rejected: {exc}") from exc

    @property
    def _verifies_signature(self) -> bool:
        return self.grant_verifier is not None and self.grant_token is not None
