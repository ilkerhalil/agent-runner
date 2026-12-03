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
    McpError,
    ModelUnpriced,
    RunnerError,
    TaskStalled,
    ToolDriftDetected,
    ToolNotAllowed,
    ToolScopeDenied,
)
from .mcp import (
    HttpTransport,
    McpGateway,
    McpLock,
    McpSession,
    McpTool,
    StdioTransport,
)
from .model import FakeModel, ModelClient, ModelResponse, OpenAICompatModel, ToolCall, Usage
from .otel import otel_sink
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
    "HttpTransport",
    "ManifestRejected",
    "McpError",
    "McpGateway",
    "McpLock",
    "McpSession",
    "McpTool",
    "ModelClient",
    "ModelResponse",
    "ModelUnpriced",
    "OpenAICompatModel",
    "otel_sink",
    "RunContext",
    "RunResult",
    "RunnerError",
    "Span",
    "StdioTransport",
    "TaskStalled",
    "Telemetry",
    "ToolCall",
    "ToolDriftDetected",
    "ToolNotAllowed",
    "ToolRegistry",
    "ToolScopeDenied",
    "ToolSpec",
    "Usage",
]
