"""Run journal: çalıştırmaların satır bazlı kaydı.

Span'lar operasyon içindir (yüksek hacim, kısa ömür). Journal ise *vaka adayı*
üretmek için: bir koşunun görevi, çıktısı ve sonucu. `evalkit import-traces`
bunu okuyup dataset taslağı çıkarır; etiketleme insan işidir.

Gizlilik notu: görev metni burada tutulur. Journal varsayılan olarak kapalıdır;
açan taraf PII politikasını kendi belirler ve dosyayı dataset deposu gibi
korur. `redact` kancası, yazmadan önce alanları maskelemek içindir.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class JournalEntry:
    run_id: str
    agent: str
    tenant: str
    version: str
    env: str
    manifest_hash: str
    status: str
    started_at: str
    finished_at: str
    task: dict[str, Any] | None = None
    output: Any = None
    error: str | None = None
    cost_usd: float = 0.0
    model_calls: int = 0
    tool_calls: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "agent": self.agent,
            "tenant": self.tenant,
            "version": self.version,
            "env": self.env,
            "manifest_hash": self.manifest_hash,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "task": self.task,
            "output": self.output,
            "error": self.error,
            "cost_usd": round(self.cost_usd, 8),
            "model_calls": self.model_calls,
            "tool_calls": self.tool_calls,
        }


@dataclass
class RunJournal:
    path: Path
    redact: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    _written: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(
        self,
        *,
        run_id: str,
        agent: str,
        tenant: str,
        version: str,
        env: str,
        manifest_hash: str,
        status: str,
        task: Mapping[str, Any] | None,
        output: Any,
        error: str | None,
        cost_usd: float,
        model_calls: int,
        tool_calls: int,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
    ) -> JournalEntry:
        finished = finished_at or datetime.now(UTC)
        entry = JournalEntry(
            run_id=run_id,
            agent=agent,
            tenant=tenant,
            version=version,
            env=env,
            manifest_hash=manifest_hash,
            status=status,
            started_at=(started_at or finished).isoformat(),
            finished_at=finished.isoformat(),
            task=dict(task) if task else None,
            output=(
                output
                if output is None or isinstance(output, (str, int, float, bool, dict, list))
                else str(output)
            ),
            error=error,
            cost_usd=cost_usd,
            model_calls=model_calls,
            tool_calls=tool_calls,
        )
        payload = entry.to_json()
        if self.redact is not None:
            payload = self.redact(payload)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
        self._written += 1
        return entry

    @property
    def written(self) -> int:
        return self._written
