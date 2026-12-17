"""AgentRunner — imzalı manifest + canlı grant altında çalıştırma.

Sıra değişmez, çünkü her adım bir öncekine dayanır:

1. `resolve` — manifest imzalı, hash'i yerelde yeniden hesaplanmış, süresi geçmemiş
2. grant — yoksa ya da ölmüşse ajan hiç başlamaz
3. bütçe — manifestteki `budget_usd_per_task` ölçülür, aşılırsa görev kesilir
4. araç — manifest allowlist'i + grant kapsamı + kayıt defteri üçü birden
5. attestation — hangi sürümün çalıştığı registry'ye bildirilir (hata olsa da)

Kesme kararları istisna olarak yukarı çıkar; sessizce "0 sonuç" dönen bir ajan
denetlenemez.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from docket.manifest import AgentManifest
from docket.runtime import AgentRuntime, ResolutionError, ResolvedAgent
from docket.signers import Signer

from .budget import BudgetMeter
from .context import RunContext
from .errors import GrantRejected, ManifestRejected, RunnerError, SkillUnavailable
from .journal import RunJournal
from .model import ModelClient
from .skills import SkillLibrary
from .telemetry import Telemetry
from .tools import ToolRegistry

Handler = Callable[[RunContext], Any]


@dataclass
class RunResult:
    run_id: str
    agent: str
    tenant: str
    version: str
    env: str
    region: str
    manifest_hash: str
    output: Any = None
    cost_usd: float = 0.0
    model_calls: int = 0
    tool_calls: int = 0
    from_cache: bool = False
    scopes: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    attested: bool = False
    attest_error: str | None = None
    spans: list[dict[str, Any]] = field(default_factory=list)


class AgentRunner:
    def __init__(
        self,
        *,
        runtime: AgentRuntime,
        tools: ToolRegistry,
        model: ModelClient,
        telemetry: Telemetry | None = None,
        prices: dict[str, tuple[float, float]] | None = None,
        attest: bool = True,
        stall_factor: float = 3.0,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),  # noqa: E731
        strict_tool_calls: bool = True,
        grant_verifier: Signer | None = None,
        journal: RunJournal | None = None,
        skills: SkillLibrary | None = None,
    ) -> None:
        self.runtime = runtime
        self.tools = tools
        self.model = model
        self.telemetry = telemetry or Telemetry()
        self.prices = prices
        self.attest = attest
        self.stall_factor = stall_factor
        self.clock = clock
        self.now = now
        self.strict_tool_calls = strict_tool_calls
        self.grant_verifier = grant_verifier
        self.journal = journal
        self.skills = skills

    # -- çalıştırma ----------------------------------------------------------

    def run(
        self,
        name: str,
        handler: Handler,
        *,
        env: str = "prod",
        region: str = "default",
        routing_key: str | None = None,
        run_id: str | None = None,
    ) -> RunResult:
        run_id = run_id or uuid.uuid4().hex
        try:
            resolved = self.runtime.resolve(name, env=env, region=region, routing_key=routing_key)
        except ResolutionError as exc:
            # Manifest çözülemediyse çalıştırılacak hiçbir şey yok: model çağrısı da yok.
            raise ManifestRejected(str(exc)) from exc

        manifest = resolved.manifest_obj
        declared_skills = self._require_skills(manifest)
        grant = self._require_grant(resolved, manifest)
        budget = BudgetMeter(
            manifest.model_policy.budget_usd_per_task,
            model=self.model.name,
            prices=self.prices,
            clock=self.clock,
            stall_timeout_s=(manifest.model_policy.max_latency_p95_ms * self.stall_factor / 1000),
            max_latency_p95_ms=manifest.model_policy.max_latency_p95_ms,
        )
        ctx = RunContext(
            run_id=run_id,
            agent=resolved.agent,
            tenant=resolved.tenant,
            version=resolved.version,
            env=resolved.env,
            manifest=manifest,
            grant=grant,
            model=self.model,
            tools=self.tools,
            budget=budget,
            telemetry=self.telemetry,
            strict_tool_calls=self.strict_tool_calls,
            now=self.now,
            grant_token=resolved.grant_token,
            grant_verifier=self.grant_verifier,
            runtime=self.runtime,
            skills=self.skills,
        )
        result = RunResult(
            run_id=run_id,
            agent=resolved.agent,
            tenant=resolved.tenant,
            version=resolved.version,
            env=resolved.env,
            region=resolved.region,
            manifest_hash=resolved.manifest_hash,
            from_cache=resolved.from_cache,
            scopes=ctx.scopes,
            skills=declared_skills,
        )

        try:
            with self.telemetry.span(
                "agent.run",
                run_id,
                **{
                    "agent.name": resolved.agent,
                    "agent.version": resolved.version,
                    "agent.env": resolved.env,
                    "agent.region": resolved.region,
                    "agent.manifest_hash": resolved.manifest_hash,
                    "runtime.from_cache": resolved.from_cache,
                    "grant.scopes": list(ctx.scopes),
                    "agent.skills": list(declared_skills),
                    "grant.expires_at": grant.get("expires_at"),
                },
            ) as span:
                failure: str | None = None
                failure_code: str | None = None
                try:
                    result.output = handler(ctx)
                except BaseException as exc:
                    failure = f"{type(exc).__name__}: {exc}"
                    failure_code = getattr(exc, "code", type(exc).__name__)
                    raise
                finally:
                    result.cost_usd = budget.spent_usd
                    result.model_calls = budget.calls
                    result.tool_calls = ctx.tool_calls
                    span.attributes.update(
                        {
                            "budget.spent_usd": round(budget.spent_usd, 8),
                            "budget.calls": budget.calls,
                            "tool.calls": ctx.tool_calls,
                            "task.duration_ms": round(budget.elapsed_ms, 2),
                        }
                    )
                    # Attestation hata durumunda da yazılır: "hangi sürüm çalıştı" sorusu
                    # görevin başarılı olup olmadığına bağlı değildir.
                    if self.attest:
                        self._attest(
                            resolved,
                            result,
                            span,
                            outcome=(
                                "ok"
                                if failure is None
                                else "aborted"
                                if failure_code == "agent_frozen"
                                else "error"
                            ),
                            error_code=failure_code,
                        )
                    if self.journal is not None:
                        self.journal.write(
                            run_id=run_id,
                            agent=resolved.agent,
                            tenant=resolved.tenant,
                            version=resolved.version,
                            env=resolved.env,
                            manifest_hash=resolved.manifest_hash,
                            status="ok" if failure is None else "error",
                            task=ctx.task,
                            output=result.output if failure is None else None,
                            error=failure,
                            cost_usd=budget.spent_usd,
                            model_calls=budget.calls,
                            tool_calls=ctx.tool_calls,
                        )
        except RunnerError:
            raise
        finally:
            result.spans = [span.to_dict() for span in self.telemetry.spans]
        return result

    # -- yardımcılar ---------------------------------------------------------

    def _require_skills(self, manifest: AgentManifest) -> tuple[str, ...]:
        """İlan edilen becerilerin bu deployment'ta gerçekten bulunduğunu doğrular.

        Kapı "katalogda kayıtlı mı" diye sorar, bu ise "imajda var mı". İkincisi sorulmazsa ajan,
        ilan ettiği yeteneği hiç yüklemeden koşar; trace'e "claim-brief kullandı" yazar ve kimse
        fark etmez. Bu yüzden eksik beceri model çağrısından, grant denetiminden ve bütçe
        ölçümünden *önce* reddedilir — hiçbir yan etki üretilmemiş olur.
        """
        declared = tuple(dict.fromkeys(manifest.skills or ()))
        if not declared:
            return ()
        if self.skills is None:
            raise SkillUnavailable(
                "manifest declares skills but the runner was started without a skill library: "
                + ", ".join(declared)
            )
        absent = self.skills.missing(declared)
        if absent:
            raise SkillUnavailable(
                "manifest declares skills that are not in the library: " + ", ".join(absent)
            )
        return declared

    def _require_grant(self, resolved: ResolvedAgent, manifest: AgentManifest) -> dict[str, Any]:
        needs_grant = bool(manifest.data_scopes or manifest.tools)
        if resolved.grant is None:
            if needs_grant:
                raise GrantRejected(
                    "resolve response carries no grant but the manifest declares scopes or tools"
                )
            return {}
        grant = resolved.grant
        if set(grant.get("scopes") or []) != set(manifest.data_scopes):
            raise GrantRejected("grant scopes do not match the manifest")
        raw = grant.get("expires_at")
        if not isinstance(raw, str):
            raise GrantRejected("grant carries no expiry")
        try:
            expires_at = datetime.fromisoformat(raw)
        except (TypeError, ValueError) as exc:
            raise GrantRejected("grant expiry is invalid") from exc
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= self.now():
            raise GrantRejected(f"grant expired at {expires_at.isoformat()}")
        return grant

    def _attest(
        self,
        resolved: ResolvedAgent,
        result: RunResult,
        span: Any,
        *,
        outcome: str,
        error_code: str | None,
    ) -> None:
        try:
            self.runtime.attest(
                resolved,
                run_id=result.run_id,
                outcome=outcome,
                error_code=error_code,
                cost_usd=result.cost_usd,
            )
            result.attested = True
        except ResolutionError as exc:  # registry kapalı: görev bitti, kanıt yazılamadı
            result.attest_error = str(exc)
            span.attributes["attest.error"] = str(exc)
