"""Gerçek registry + gerçek Postgres üzerinde uçtan uca kanıt.

Sahte registry sözleşmeyi doğrular; bu betik *ürünü* doğrular: ajan kaydı → sürüm →
eval → terfi → imzalı resolve → runner çalıştırması → attestation satırı → kapsama
metriği. Hepsi HTTP üzerinden, ayrı bir uvicorn süreciyle.

Çalıştırma:
    docker compose -f ../agentic-framework/docker-compose.yml up -d db
    uv run python examples/e2e_real_registry.py

Betik her çalıştırmada yeni bir semver üretir, tekrar edilebilir.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

RUNNER_ROOT = Path(__file__).resolve().parents[1]
FRAMEWORK_ROOT = RUNNER_ROOT.parent / "agentic-framework"

TENANT = "acme"
AGENT = "claim-triage-runner-e2e"
SIGNING_KEY = "e2e-signing-key-with-enough-entropy-for-hmac"
DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://registry:registry@127.0.0.1:5433/agentregistry"
)
KEYS = {
    "e2e-publisher": {"actor": "e2e-ci", "roles": ["publisher"], "tenants": ["*"]},
    "e2e-runtime": {"actor": "e2e-runtime", "roles": ["runtime"], "tenants": ["*"]},
    "e2e-security": {"actor": "e2e-sec", "roles": ["security"], "tenants": ["*"]},
}

os.environ["DATABASE_URL"] = DATABASE_URL
os.environ["REGISTRY_API_KEYS"] = json.dumps(KEYS)
os.environ["REGISTRY_SIGNING_KEY"] = SIGNING_KEY
os.environ["REGISTRY_REGION"] = "default"

PUB = {"Authorization": "Bearer e2e-publisher"}
RUN = {"Authorization": "Bearer e2e-runtime"}
SEC = {"Authorization": "Bearer e2e-security"}


def step(msg: str) -> None:
    print(f"\n▸ {msg}")


def ok(msg: str) -> None:
    print(f"  ✓ {msg}")


def detail(msg: str) -> None:
    print(f"  · {msg}")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def call(
    method: str, url: str, headers: dict[str, str], body: dict | None = None
) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", **headers},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


def main() -> int:
    if not (FRAMEWORK_ROOT / "pyproject.toml").exists():
        print(f"framework repo not found at {FRAMEWORK_ROOT}", file=sys.stderr)
        return 2

    env = os.environ.copy()

    step("0. schema (migrations applied, idempotent)")
    init = subprocess.run(
        ["uv", "run", "--project", str(FRAMEWORK_ROOT), "docket", "init-db"],
        cwd=FRAMEWORK_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    if init.returncode != 0:
        print(init.stdout + init.stderr, file=sys.stderr)
        return 2
    ok(f"{DATABASE_URL.rsplit('/', 1)[-1]} schema up to date")

    # Sunucu ayrı bir süreç: kontrol düzlemi veri düzleminden gerçekten ayrı.
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    server = subprocess.Popen(
        [
            "uv",
            "run",
            "--project",
            str(FRAMEWORK_ROOT),
            "docket",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=FRAMEWORK_ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(400):
        try:
            with urllib.request.urlopen(f"{base}/healthz", timeout=1) as resp:
                if resp.status == 200:
                    break
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            time.sleep(0.1)
    else:
        server.terminate()
        print("registry did not start", file=sys.stderr)
        return 2
    ok(f"registry listening on {base} (pid {server.pid})")

    try:
        version = f"1.0.{int(datetime.now(UTC).timestamp()) % 10000}"

        step("1. catalogs (gate needs tools, model and the owning team)")
        for name, owner, desc in (
            ("kb.search", "platform", "Search the knowledge base (read-only)"),
            ("crm.lookup", "claims-platform", "Read a claim"),
        ):
            status, _ = call(
                "PUT",
                f"{base}/v1/catalogs/tools/{name}",
                PUB,
                {"owner": owner, "description": desc, "required_scopes": []},
            )
            assert status == 200, status
        status, _ = call(
            "PUT",
            f"{base}/v1/catalogs/models/fake-small",
            PUB,
            {
                "provider": "internal",
                "note": "scripted model for tests",
                "version": "1.0.0",
                "released_at": "2026-06-01",
            },
        )
        assert status == 200, status
        status, _ = call(
            "PUT",
            f"{base}/v1/catalogs/teams/claims-platform",
            PUB,
            {"on_call": "claims-nobet", "allowed_scopes": ["claims:read", "kb:read"]},
        )
        assert status == 200, status
        ok("2 tools · 1 model · 1 team registered")

        step("2. register the agent")
        status, body = call(
            "POST",
            f"{base}/v1/agents",
            PUB,
            {
                "name": AGENT,
                "tenant": TENANT,
                "owner_team": "claims-platform",
                "purpose": "Triage incoming claims and route them to the right desk",
                "criticality": "medium",
                "data_classification": "confidential",
            },
        )
        assert status in (201, 409), (status, body)
        ok(f"{TENANT}/{AGENT} {'created' if status == 201 else 'already registered'}")

        step(f"3. immutable version {version}")
        manifest = {
            "agent": AGENT,
            "version": version,
            "owner": "claims-platform",
            "tenant": TENANT,
            "purpose": "Triage incoming claims and route them to the right desk",
            "model_policy": {
                "primary": "fake-small",
                "budget_usd_per_task": 0.05,
                "max_latency_p95_ms": 4000,
            },
            "tools": ["kb.search", "crm.lookup"],
            "data_scopes": ["claims:read", "kb:read"],
            "evals": {"suite": "triage", "min_success_rate": 0.9, "must_pass": ["regression-core"]},
            "sla": {"availability": 99.5, "fallback": "queue-for-human"},
        }
        status, body = call(
            "POST",
            f"{base}/v1/agents/{TENANT}/{AGENT}/versions",
            PUB,
            {"manifest": manifest, "git_commit": "e2e"},
        )
        assert status == 201, (status, body)
        manifest_hash = body["manifest_hash"]
        ok(f"manifest_hash {manifest_hash[:34]}…")

        step("4. eval evidence + validate")
        eval_result = {
            "suite": "triage",
            "success_rate": 0.947,
            "total_cases": 300,
            "dataset_hash": "sha256:"
            + "7b1e4c9a2f8d35e60c1b7a94d2f8e31c5a6b0d7e9c4f2a8b3d6e1f0c9a7b5d2e",
            "harness_version": "evalkit-1.3.0",
            "started_at": "2026-12-01T09:12:03Z",
            "finished_at": "2026-12-01T09:41:27Z",
            "suites": {
                "regression-core": {"passed": True, "success_rate": 0.95, "total_cases": 150},
                "adversarial": {"passed": True, "success_rate": 0.944, "total_cases": 150},
            },
        }
        status, body = call(
            "POST",
            f"{base}/v1/agents/{TENANT}/{AGENT}/versions/{version}:validate",
            PUB,
            eval_result,
        )
        assert status == 200, (status, body)
        ok(f"state {body['state']} · success_rate {eval_result['success_rate']}")

        step("5. promote — the gate re-runs server-side")
        status, body = call(
            "POST",
            f"{base}/v1/agents/{TENANT}/{AGENT}/versions/{version}:promote",
            PUB,
            {"env": "prod"},
        )
        assert status == 200, (status, body)
        ok(f"active in {body.get('env', 'prod')}")

        step("6. runner: resolve → grant → model → tools → attest")
        from docket.runtime import AgentRuntime  # noqa: PLC0415
        from docket.signers import HmacSigner  # noqa: PLC0415

        from docket_runner import (  # noqa: PLC0415
            AgentRunner,
            FakeModel,
            ModelResponse,
            ToolNotAllowed,
            ToolRegistry,
            ToolSpec,
            Usage,
        )
        from docket_runner.model import ToolCall  # noqa: PLC0415

        runtime = AgentRuntime(
            base_url=base,
            api_key="e2e-runtime",
            signing_key=SIGNING_KEY,
            grant_verifier=HmacSigner(SIGNING_KEY),
            tenant=TENANT,
            cache_dir=RUNNER_ROOT / ".e2e-cache",
        )
        tools = ToolRegistry(
            [
                ToolSpec(
                    name="kb.search",
                    handler=lambda args: {"hits": 2, "query": args.get("q")},
                    required_scopes=("kb:read",),
                ),
                ToolSpec(
                    name="crm.lookup",
                    handler=lambda args: {"claim": args.get("id"), "status": "open"},
                    required_scopes=("claims:read",),
                ),
            ]
        )
        model = FakeModel(
            [
                ModelResponse(
                    tool_calls=(ToolCall(name="crm.lookup", args={"id": "CLM-42"}),),
                    usage=Usage(1200, 40),
                ),
                ModelResponse(text="Routed CLM-42 to the motor desk.", usage=Usage(1500, 30)),
            ]
        )

        def triage(ctx) -> str:
            first = ctx.complete([{"role": "user", "content": "Triage CLM-42"}])
            for tool_call in first.tool_calls:
                ctx.call_tool(tool_call.name, tool_call.args)
            return ctx.complete(ctx.messages).text or ""

        runner = AgentRunner(runtime=runtime, tools=tools, model=model)
        result = runner.run(AGENT, triage, env="prod")
        ok(f"{result.agent}@{result.version} · {result.output}")
        ok(
            f"cost ${result.cost_usd:.6f} · {result.model_calls} model calls · "
            f"{result.tool_calls} tool calls"
        )
        ok(f"attested={result.attested} run_id={result.run_id}")

        step("7. enforcement inside that same resolved version")
        try:
            runner.run(AGENT, lambda ctx: ctx.call_tool("crm.delete", {"id": "CLM-42"}))
        except ToolNotAllowed as exc:
            ok(f"unlisted tool refused: {exc}")

        step("8. database: the attestation row really exists")
        # Runner'ın venv'inde psycopg yok (ayrımın kanıtı): sorgu sunucunun venv'inde koşar.
        sql = (
            "SELECT a.run_id, v.semver, a.env, a.region, a.manifest_hash, a.reported_by "
            "FROM runtime_attestation a JOIN agent_version v ON v.id = a.version_id "
            "WHERE a.run_id = %s"
        )
        script = (
            "import json,os,psycopg\n"
            "with psycopg.connect(os.environ['DATABASE_URL']) as c, c.cursor() as cur:\n"
            f"    cur.execute({sql!r}, {[result.run_id]!r})\n"
            "    print(json.dumps(cur.fetchall(), default=str))\n"
        )
        out = subprocess.run(
            ["uv", "run", "--project", str(FRAMEWORK_ROOT), "python", "-c", script],
            cwd=FRAMEWORK_ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        if out.returncode != 0:
            print(out.stdout + out.stderr, file=sys.stderr)
            return 2
        rows = json.loads(out.stdout.strip().splitlines()[-1])
        assert rows, "attestation row missing"
        row = rows[0]
        detail(f"runtime_attestation: {row[0][:16]}… {row[1]} {row[2]}/{row[3]} by {row[5]}")
        assert row[4] == result.manifest_hash, (
            "attested manifest_hash differs from the resolved one"
        )

        step("9. coverage metric from the registry")
        req = urllib.request.Request(f"{base}/metrics", headers=SEC)
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 200
            metrics = resp.read().decode("utf-8")
        coverage = [
            ln
            for ln in metrics.splitlines()
            if ln.startswith("agent_registry_runtime_coverage_ratio")
            or ln.startswith("agent_registry_attestations_total")
        ]
        for ln in coverage:
            detail(ln.strip())

        step("10. ledger: the signed root that covers this run")
        status, root = call("GET", f"{base}/v1/transparency/root", SEC)
        assert status == 200, (status, root)
        detail(f"tree_size {root['tree_size']} · root {root['root_hash'][:28]}…")
        detail(f"signed_at {root['signed_at']} · signature {root['signature'][:24]}…")
        print(
            "\nDone: register → version → eval → promote → signed resolve → "
            "enforced run → attestation → coverage.\n"
        )
        return 0
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()


if __name__ == "__main__":
    raise SystemExit(main())
