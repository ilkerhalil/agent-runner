"""Run journal: satır bazlı kayıt, `evalkit import-traces` ile aynı biçim."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from docket_runner import AgentRunner, FakeModel, ModelResponse, RunContext, Usage
from docket_runner.errors import ToolNotAllowed
from docket_runner.journal import RunJournal


def test_journal_records_task_output_and_cost(registry, runtime, tools, tmp_path: Path) -> None:
    journal = RunJournal(tmp_path / "runs.jsonl")
    runner = AgentRunner(
        runtime=runtime,
        tools=tools,
        model=FakeModel([ModelResponse(text="routed", usage=Usage(100, 20))]),
        journal=journal,
    )

    def handler(ctx: RunContext) -> str:
        ctx.task = {"text": "Motor hasarı"}
        return ctx.complete([{"role": "user", "content": "Motor hasarı"}]).text or ""

    runner.run("claim-triage", handler)

    rows = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    entry = rows[0]
    assert entry["status"] == "ok"
    assert entry["task"] == {"text": "Motor hasarı"}
    assert entry["output"] == "routed"
    assert entry["model_calls"] == 1
    assert entry["cost_usd"] > 0
    assert entry["version"] == "2.3.1"
    assert journal.written == 1


def test_journal_records_a_failed_run_without_an_output(
    registry, runtime, tools, tmp_path: Path
) -> None:
    journal = RunJournal(tmp_path / "runs.jsonl")
    runner = AgentRunner(
        runtime=runtime,
        tools=tools,
        model=FakeModel([ModelResponse(text="x", usage=Usage(10, 5))]),
        journal=journal,
    )

    with pytest.raises(ToolNotAllowed):
        runner.run("claim-triage", lambda ctx: ctx.call_tool("crm.delete", {"id": "1"}))

    entry = json.loads((tmp_path / "runs.jsonl").read_text().splitlines()[0])
    assert entry["status"] == "error"
    assert entry["output"] is None
    assert "tool_not_allowed" in entry["error"] or "ToolNotAllowed" in entry["error"]


def test_redact_hook_runs_before_the_line_is_written(
    registry, runtime, tools, tmp_path: Path
) -> None:
    def redact(payload: dict) -> dict:
        payload["task"] = {"text": "[redacted]"}
        return payload

    journal = RunJournal(tmp_path / "runs.jsonl", redact=redact)
    runner = AgentRunner(
        runtime=runtime,
        tools=tools,
        model=FakeModel([ModelResponse(text="ok", usage=Usage(5, 5))]),
        journal=journal,
    )

    def handler(ctx: RunContext) -> str:
        ctx.task = {"text": "hasta adı: Ayşe"}
        return ctx.complete([]).text or ""

    runner.run("claim-triage", handler)
    entry = json.loads((tmp_path / "runs.jsonl").read_text().splitlines()[0])
    assert entry["task"] == {"text": "[redacted]"}
