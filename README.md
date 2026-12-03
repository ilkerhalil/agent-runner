# agent-runner

**The half of the registry contract that runs.**

The [agent registry](https://github.com/ilkerhalil/agent-registry) decides *what may run*: immutable
manifests, a promotion gate, a signed `resolve`, append-only audit. None of that measures what a
running agent actually does. A manifest can promise `budget_usd_per_task: 0.05` and
`data_scopes: [claims:read]`, and the process is free to ignore both.

This runner is where those promises become facts. It resolves the signed manifest, verifies the
grant, and then sits on the only two doors an agent has:

```
resolve (signed) ─► grant (live) ─► ctx.complete()  ─► metered model call
                                 └─► ctx.call_tool() ─► allowlist + scope check, then handler
```

There is no third door. `ctx.model` is not the model client, it is the meter; `ctx.tools` is not the
registry, it is the dispatcher. An agent handler cannot reach past either one.

## What it enforces

| Manifest field | Enforced by | When it stops the run |
|---|---|---|
| signed manifest, `manifest_hash` | `agent_registry.runtime` (re-hashes locally) | before the run starts |
| `data_scopes` | `RunContext.call_tool` vs the grant | before the handler executes |
| `tools` | allowlist in `call_tool` + tool set offered to the model | before the handler executes |
| `budget_usd_per_task` | `BudgetMeter.charge` after every model call | on the call that crosses the limit |
| `max_latency_p95_ms` | stall guard at `p95 × 3` | on a genuine hang |
| — | `runtime.attest` | writes the version that ran, even after an abort |

Measured, not asserted: every model call, every tool call and the run itself emit a span with
tokens, cost, latency and the manifest hash they ran under.

## What it deliberately does not do

- **No prompt framework, no orchestration graph.** The handler is your code; the runner only gates
  what it can reach.
- **The signature is verified once, at resolve.** Per-call re-verification would need the raw grant
  token, which the SDK currently drops. The runner re-checks expiry and scopes on *every* tool call,
  which is the part that changes during a long task.
- **`required_scopes` for a tool lives here, not in the registry.** The registry's `tool_catalog`
  holds owner and description, not a scope mapping. When that column exists, this table reads it.
- **Attestation records *which version ran*, not whether it succeeded.** Outcome lives in spans, not
  in the audit ledger — high-volume, low-signal data does not belong in an append-only table.
- **No price table for a model means no run.** `ModelUnpriced` is raised rather than letting the
  budget silently measure zero.

## Usage

```python
from agent_registry.runtime import AgentRuntime
from agent_runner import AgentRunner, FakeModel, ToolRegistry, ToolSpec, Usage

runtime = AgentRuntime(
    base_url="http://127.0.0.1:8100",
    api_key=os.environ["REGISTRY_RUNTIME_KEY"],
    signing_key=os.environ["REGISTRY_SIGNING_KEY"],
    grant_verifier=HmacSigner(os.environ["REGISTRY_GRANT_KEY"]),
    tenant="acme",
)

tools = ToolRegistry(
    [
        ToolSpec(name="kb.search", handler=search_kb, required_scopes=("kb:read",)),
        ToolSpec(name="crm.lookup", handler=lookup_claim, required_scopes=("claims:read",)),
    ]
)

runner = AgentRunner(runtime=runtime, tools=tools, model=my_model)


def triage(ctx):
    first = ctx.complete([{"role": "user", "content": f"Triage claim {ctx.state['id']}"}])
    for call in first.tool_calls:
        ctx.call_tool(call.name, call.args)
    return ctx.complete(ctx.messages).text


result = runner.run("claim-triage", triage, env="prod")
print(result.version, result.cost_usd, result.attested)
```

Run the demo — seven steps, no database, no API key:

```bash
uv run python examples/demo.py
```

```
▸ 1. Signed resolve — the runtime does not trust the registry blindly
  ✓ claim-triage@2.3.1 · sha256:6ee8c3d87b0849aec9d1a…
  · scopes claims:read, kb:read · tools kb.search, crm.lookup

▸ 2. The model is only ever offered the manifest's tools
  ✓ answer: Routed CLM-42 to the motor desk.
  · tools offered to the model: kb.search, crm.lookup
  ✓ cost $0.000357 · 2 model calls · 1 tool call

▸ 3. A tool outside the manifest never reaches its handler
  ✓ refused: tool 'crm.delete' is not listed in manifest.tools
  · handlers executed so far: kb.search

▸ 4. The model asking for it is rejected at the response, before dispatch
  ✓ refused: model requested tools that are not in the manifest: ['crm.delete']

▸ 5. budget_usd_per_task is measured, not believed
  ✓ cut after 2 calls: task cost $0.090000 exceeds budget $0.050000

▸ 6. Every step leaves a span; the run is attested
  ✓ agent.run   ok       1.4ms  agent.name=claim-triage, agent.version=2.3.1
  ✓ model.call  ok       0.0ms  model.name=fake-small, model.tools_offered=2
  ✓ tool.call   ok       0.0ms  tool.name=kb.search, tool.result_type=dict
  ✓ model.call  ok       0.0ms  model.name=fake-small, model.tools_offered=2

▸ 7. Registry is down: the signed cache keeps the agent running
  ✓ from_cache=True · claim-triage@2.3.1 · attested=False
  · attestation error: registry 503: {"detail": "registry is down"}
```

## Proof against the real registry

`examples/e2e_real_registry.py` starts a real uvicorn registry on a free port against Postgres,
seeds the catalogs, registers the agent, creates a version, records eval evidence, promotes it
(the gate re-runs server-side), runs the runner over HTTP, and then reads the attestation row back
from the database. Captured output, 2026-12-03:

```
▸ 5. promote — the gate re-runs server-side
  ✓ active in prod

▸ 6. runner: resolve → grant → model → tools → attest
  ✓ claim-triage-runner-e2e@1.0.488 · Routed CLM-42 to the motor desk.
  ✓ cost $0.000447 · 2 model calls · 1 tool calls
  ✓ attested=True run_id=e43215da2452475f…

▸ 7. enforcement inside that same resolved version
  ✓ unlisted tool refused: tool 'crm.delete' is not listed in manifest.tools

▸ 8. database: the attestation row really exists
  · runtime_attestation: e43215da2452475f… 1.0.488 prod/default by e2e-runtime

▸ 9. coverage metric from the registry
  · agent_registry_attestations_total{tenant="acme"} 8
  · agent_registry_runtime_coverage_ratio{tenant="acme"} 1.0000
```

Status: 15 tests, 95% line coverage, `ruff` and `mypy` clean.

## Layout

```
src/agent_runner/
  runner.py      AgentRunner.run: resolve → grant → budget → handler → attest
  context.py     RunContext: the two choke points (complete, call_tool)
  budget.py      cost metering, stall guard
  tools.py       ToolSpec / ToolRegistry (handler + required scopes)
  model.py       ModelClient protocol, FakeModel, OpenAICompatModel
  telemetry.py   spans (JSON-ready, sink-able)
  pricing.py     USD per 1M tokens, fail-closed on unknown models
```

Tests start a fake registry over real HTTP: same signing payload, same HMAC, same grant shape, same
401/503 behaviour — only the Postgres behind it is missing.
