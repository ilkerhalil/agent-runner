"""Çalıştırma hataları.

Hepsi fail-closed: bir hata fırlatıldığında hiçbir model çağrısı ve hiçbir araç
yan etkisi üretilmemiş olur. `code` alanı span'lara ve operasyon raporlarına
yazılır, bu yüzden sabit ve kararlıdır.
"""

from __future__ import annotations


class RunnerError(Exception):
    """Çalıştırma reddedildi ya da yarıda kesildi."""

    code = "runner_error"


class ManifestRejected(RunnerError):
    """Sürüm doğrulanamadı (imza, hash, süre, kimlik)."""

    code = "manifest_rejected"


class GrantRejected(RunnerError):
    """Grant yok, süresi dolmuş, imzası bozuk veya manifestle uyuşmuyor."""

    code = "grant_rejected"


class SkillUnavailable(RunnerError):
    """Manifest bir beceri ilan ediyor ama paket bu deployment'ta yok ya da boş."""

    code = "skill_unavailable"


class ToolNotAllowed(RunnerError):
    """Araç manifestte yok ya da çalışma zamanına kaydedilmemiş."""

    code = "tool_not_allowed"


class ToolScopeDenied(RunnerError):
    """Araç çalışıyor ama grant gerekli kapsamı taşımıyor."""

    code = "tool_scope_denied"


class BudgetExceeded(RunnerError):
    """Görev manifestteki `budget_usd_per_task` sınırını aştı."""

    code = "budget_exceeded"


class TaskStalled(RunnerError):
    """Tek bir çağrı, p95 hedefinin kat be kat üstünde takıldı."""

    code = "task_stalled"


class ModelUnpriced(RunnerError):
    """Modelin fiyatı bilinmiyor; bütçe ölçülemezse bütçe zorlanamaz."""

    code = "model_unpriced"


class ToolDriftDetected(RunnerError):
    """Onaylanan araç şeması canlı MCP sunucusundakiyle uyuşmuyor (rug-pull)."""

    code = "tool_drift"


class McpError(RunnerError):
    """MCP sunucusu hata döndürdü ya da protokolü konuşmadı."""

    code = "mcp_error"


class CatalogError(RunnerError):
    """Registry kataloğu okunamadı ya da araç için onay kaydı yok."""

    code = "catalog_error"
