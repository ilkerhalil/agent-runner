# docket-runner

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
| MCP tool schemas | `mcp.lock.json` vs the live `tools/list` hash | before the run builds any tools |
| `skills` | `SkillLibrary` — `<root>/<name>/SKILL.md` must exist and be non-empty | before the grant check and the first model call |
| — | `runtime.attest` | writes the version that ran, even after an abort |

Measured, not asserted: every model call, every tool call and the run itself emit a span with
tokens, cost, latency and the manifest hash they ran under.

## What it deliberately does not do

- **No prompt framework, no orchestration graph.** The handler is your code; the runner only gates
  what it can reach.
- **The grant signature is re-verified only if you give the runner a verifier.** Pass
  `grant_verifier=` and `verify_grant` runs on every tool call, with the tool name as the audience;
  leave it out and the run span records `grant.signature_per_call=false` instead of pretending.
- **`required_scopes` comes from the registry approval when you pass `--registry`**; the flag exists
  because the runtime role cannot read catalogs, so the lock (built by CI with a publisher key) is the
  only copy the runner sees. Without `--registry`, the lock's scopes are whatever the CLI was given.
- **Attestation records *which version ran*, not whether it succeeded.** Outcome lives in spans, not
  in the audit ledger — high-volume, low-signal data does not belong in an append-only table.
- **No price table for a model means no run.** `ModelUnpriced` is raised rather than letting the
  budget silently measure zero.

## Skills: the gate asks if it is registered, the runner asks if it shipped

The registry gate refuses a manifest that declares a skill the catalog does not know, or one whose
`required_scopes` the manifest does not cover. That is a question about the catalogue, and it cannot
answer the next one: **is the package actually in this image?** A manifest can pass the gate and then
run on a deployment where the skill's instructions were never copied in — the agent silently drops a
capability it advertises, and the trace still shows the skill's name.

So `AgentRunner(skills=SkillLibrary(path))` checks the declared skills against the directory before
the grant check and before the first model call. Anything missing — or a `SKILL.md` that is empty —
raises `SkillUnavailable` (`skill_unavailable`) with the names, and no prompt is ever sent. The handler
reads the instructions through `ctx.skill("claim-brief")`, which also refuses a skill the manifest did
not declare, even when the file happens to be on disk. Declared skills land on the run span as
`agent.skills`, so a trace says which capabilities were in play rather than implying them.

## MCP tools: approve the schema, not just the name

A registry approves the *name* `kb.search`. In MCP the name survives a schema change: the same tool
can add a `tenant` parameter after approval and quietly become a different tool. The runner closes
that gap with a lock file (`mcp.lock.json`) that pins each tool's canonical schema hash and the scopes
it needs. Drift — changed schema, removed tool, or a different endpoint — stops the agent before it
has any tools at all.

```bash
# 1. approve the schema in the registry (publisher or security role)
curl -sS -X PUT http://127.0.0.1:8100/v1/catalogs/tools/kb.search \
  -H "Authorization: Bearer $PUB_KEY" -H 'Content-Type: application/json' \
  -d '{"owner":"platform","schema_hash":"sha256:2db5…","required_scopes":["kb:read"]}'

# 2. CI writes the lock from the live server, checked against that approval
REGISTRY_API_KEY=$PUB_KEY docket-runner mcp-lock --server kb \
  --command "python mcp_server.py" --registry http://127.0.0.1:8100 --out mcp.lock.json

# 3. every build verifies the live schema still matches the lock
docket-runner mcp-verify --server kb --command "python mcp_server.py"
```

Step 2 also *reports what it read*: before deciding, `mcp-lock --registry` posts each live tool's
schema hash, server and fingerprint to `POST /v1/catalogs/tools/{name}/observations`. That is why a
rug-pull shows up in the registry's audit trail even though the lock write is refused — the drift is
evidence, and evidence should not depend on the write succeeding. A failed report is a warning on
stderr, not a failed build; `--no-report` keeps a run fully offline.

Approval has two homes on purpose: the registry holds the decision (with an audit entry and an
owner), the lock file holds the copy the runtime reads — a runtime key cannot read catalogs, and a
lock that only lived in the database would be invisible in review. `mcp-lock --registry` refuses to
write anything when the live schema differs from the approved hash, or when a tool has no approval at
all (`--allow-unapproved` exists for local trials and still pins the hash).

```
▸ 3. The server ships a schema change after approval (rug-pull)
  · kb.search    CHANGED
  · kb.article   same
▸ 4. The same agent now refuses to start
  ✓ refused: MCP tool kb/kb.search drifted: approved sha256:2db5826642ab… but live schema hashes to sha256:31fa4686614f…

Done: approve → run through MCP → schema drifts → run refused.
```

Run it: `uv run python examples/mcp_demo.py` (real subprocess MCP server over stdio, no network).

Tool calls go through `McpSession.call_tool`, so scopes, spans and the budget meter behave exactly
as they do for local handlers. HTTP JSON-RPC servers work the same way via `HttpTransport`.

## Run journal: production runs become eval candidates

`AgentRunner(..., journal=RunJournal("runs.jsonl"))` writes one line per run — task, output, status,
cost, version — and `docket-evalkit import-traces` turns it into a dataset draft. A failed run lands with
`status: "error"` and no output, so it can never be mistaken for a passing case. The journal is off by
default because it stores task text; `redact=` runs before the line is written.

```python
journal = RunJournal("runs.jsonl", redact=lambda row: {**row, "task": {"text": "[masked]"}})
```

## Telemetry

Every span is a dict; pass a sink and they leave the process:

```python
from docket_runner import otel_sink

runner = AgentRunner(..., telemetry=Telemetry(sink=otel_sink("claim-triage")))  # needs [otel] extra
runner = AgentRunner(..., telemetry=Telemetry(sink=lambda span: log.info(json.dumps(span))))
```

## Install

```bash
pip install docket-runner
```

`0.1.1` is on PyPI, published by tag from this repository. It depends on
`docket-sdk` only: no FastAPI, no psycopg, no server.

## Usage

```python
from docket import AgentRuntime, HmacSigner
from docket_runner import AgentRunner, FakeModel, ToolRegistry, ToolSpec, Usage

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

Status: 62 tests, 94% line coverage, `ruff` and `mypy` clean — CI runs all three on every push.

## Stopping a running agent, measured

`:freeze` on the registry is only half a guarantee; the other half is that a process already
mid-run stops. `examples/e2e_freeze.py` proves the pair and prints the number it measured:

```
▸ 2. run starts (steps of 200 ms, TTL 2.0 s)
  ✓ run is working: 3 steps completed

▸ 3. operator freezes the agent (HTTP, security role)
  ✓ frozen · cursor 5 · reason recorded
  ✓ resolve now 423 agent_frozen · yeni koşu başlamaz

▸ 4. measured
  · error_code agent_frozen
  · freeze → abort: 1592 ms (TTL 2000 ms)
  · steps completed before the abort: 10

▸ 5. the abort is in the ledger, not just in the log
  · attestation: outcome=aborted error_code=agent_frozen v2.0.8174
```

Three consecutive runs: **1592, 1589, 1593 ms** to stop, 200 ms per step. The bound is the SDK's
revocation cache TTL (2 s default), not the grant lifetime: `RunContext.complete()` and `call_tool()`
check the cached answer before every step, so the worst case is one TTL window plus the current step.

- A frozen run is attested as `outcome=aborted`, `error_code=agent_frozen` — an abort, not an error
  to be triaged, and it never becomes an eval case.
- If the registry is unreachable for longer than `revocation_max_stale_seconds` (30 s) the run aborts
  rather than assume it is allowed: fail-closed, like an unverifiable manifest.
- `:unfreeze` is another event on the same cursor; no restart, no redeploy.

## Layout

```
src/docket_runner/
  runner.py      AgentRunner.run: resolve → grant → budget → handler → attest
  context.py     RunContext: the two choke points (complete, call_tool)
  budget.py      cost metering, stall guard
  tools.py       ToolSpec / ToolRegistry (handler + required scopes)
  model.py       ModelClient protocol, FakeModel, OpenAICompatModel
  mcp.py         MCP gateway: transports, schema hashes, lock file, drift refusal
  cli.py         docket-runner mcp-lock / mcp-verify (the CI path)
  otel.py        optional OTel sink
  telemetry.py   spans (JSON-ready, sink-able)
  pricing.py     USD per 1M tokens, fail-closed on unknown models
```

Tests start a fake registry over real HTTP: same signing payload, same HMAC, same grant shape, same
401/503 behaviour — only the Postgres behind it is missing.

## PyPI

Distribution name: **`docket-runner`** (import `docket_runner`); `0.1.0` is on the index, published
by tag from this repository. Depends on
`docket-sdk>=0.1.0,<0.2` and installs no server dependency (no FastAPI, no psycopg).

Publishing is OIDC-only: `publish.yml` runs on a `v*` tag with `environment: pypi`, and its preflight
stops early — with the owner's name — when that version already exists. No token in the repo.

