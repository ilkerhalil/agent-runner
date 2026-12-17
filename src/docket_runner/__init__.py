"""docket-runner: imzalı manifest ve canlı grant altında ajan çalıştırma.

Registry neyin çalışabileceğini söyler; runner çalışan şeyin söyleneni yaptığını
zorlar. Aradaki fark manifestte yazıp hiç ölçülmeyen alanlardır: bütçe, kapsam,
araç listesi.
"""

from .budget import BudgetMeter
from .catalog import approvals_from_catalog, fetch_tool_catalog
from .context import RunContext
from .errors import (
    BudgetExceeded,
    CatalogError,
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
from .journal import JournalEntry, RunJournal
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
    "approvals_from_catalog",
    "BudgetExceeded",
    "BudgetMeter",
    "CatalogError",
    "cost_usd",
    "FakeModel",
    "fetch_tool_catalog",
    "GrantRejected",
    "HttpTransport",
    "JournalEntry",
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
    "RunJournal",
    "RunResult",
    "RunnerError",
    "Skill",
    "SkillLibrary",
    "SkillUnavailable",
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

from .errors import SkillUnavailable  # noqa: E402
from .skills import Skill, SkillLibrary  # noqa: E402
