"""agent-runner: imzalı manifest ve canlı grant altında ajan çalıştırma.

Registry neyin çalışabileceğini söyler; runner çalışan şeyin söyleneni yaptığını
zorlar. Aradaki fark manifestte yazıp hiç ölçülmeyen alanlardır: bütçe, kapsam,
araç listesi.
"""

from .budget import BudgetMeter
from .context import RunContext
from .errors import (
    BudgetExceeded,
    GrantRejected,
    ManifestRejected,
    ModelUnpriced,
    RunnerError,
    TaskStalled,
    ToolNotAllowed,
    ToolScopeDenied,
)
from .model import FakeModel, ModelClient, ModelResponse, OpenAICompatModel, ToolCall, Usage
from .pricing import PRICES_USD_PER_MTOK, cost_usd
from .runner import AgentRunner, RunResult
from .telemetry import Span, Telemetry
from .tools import ToolRegistry, ToolSpec

__all__ = [
    "PRICES_USD_PER_MTOK",
    "AgentRunner",
    "BudgetExceeded",
    "BudgetMeter",
    "cost_usd",
    "FakeModel",
    "GrantRejected",
    "ManifestRejected",
    "ModelClient",
    "ModelResponse",
    "ModelUnpriced",
    "OpenAICompatModel",
    "RunContext",
    "RunResult",
    "RunnerError",
    "Span",
    "TaskStalled",
    "Telemetry",
    "ToolCall",
    "ToolNotAllowed",
    "ToolRegistry",
    "ToolScopeDenied",
    "ToolSpec",
    "Usage",
]
