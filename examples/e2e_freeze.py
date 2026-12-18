"""Ölçüm: `docket freeze` ile koşan ajanın durması arasındaki gerçek süre.

Sahte registry "sözleşme duruyor mu" sorusunu yanıtlar; bu betik **sayıyı** üretir:

    ajan kaydı → terfi → koşu başlar (yavaş adımlar) → `:freeze` → koşu aborts

Ölçülen değer, SDK'nın revocation önbellek TTL'i ile sınırlıdır (varsayılan 2 s): ajan her
model/araç çağrısından önce önbelleğe bakar, önbellek TTL'den eskiyse tazeler.

Çalıştırma:
    docker compose -f ../agentic-framework/docker-compose.yml up -d db
    uv run python examples/e2e_freeze.py
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

RUNNER_ROOT = Path(__file__).resolve().parents[1]
FRAMEWORK_ROOT = RUNNER_ROOT.parent / "agentic-framework"

TENANT = "acme"
AGENT = "claim-triage-freeze"
SIGNING_KEY = "e2e-signing-key-with-enough-entropy-for-hmac"
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://registry:registry@127.0.0.1:5433/agentregistry",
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

TTL_SECONDS = 2.0
STEP_SECONDS = 0.2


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


def two_step_unfreeze(base: str) -> tuple[int, dict]:
    """Sahip ekip talep eder, güvenlik onaylar; 0.8.0'dan beri tek aktör çözemez."""
    status, request = call("POST", f"{base}/v1/agents/{TENANT}/{AGENT}:request-unfreeze", PUB, {})
    if status != 200:
        return status, request
    return call(
        "POST",
        f"{base}/v1/agents/{TENANT}/{AGENT}:unfreeze?request_id={request['request_id']}",
        SEC,
    )


def main() -> int:
    if not (FRAMEWORK_ROOT / "pyproject.toml").exists():
        print(f"framework repo not found at {FRAMEWORK_ROOT}", file=sys.stderr)
        return 2

    env = os.environ.copy()

    step("0. schema")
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
        version = f"2.0.{int(datetime.now(UTC).timestamp()) % 10000}"

        step("1. catalogs + agent + promoted version")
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
        for path, body in (
            (
                "models/fake-small",
                {
                    "provider": "internal",
                    "note": "scripted model",
                    "version": "1.0.0",
                    "released_at": "2026-06-01",
                },
            ),
            (
                "teams/claims-platform",
                {"on_call": "claims-nobet", "allowed_scopes": ["claims:read", "kb:read"]},
            ),
        ):
            status, _ = call("PUT", f"{base}/v1/catalogs/{path}", PUB, body)
            assert status == 200, status

        call(
            "POST",
            f"{base}/v1/agents",
            PUB,
            {
                "name": AGENT,
                "tenant": TENANT,
                "owner_team": "claims-platform",
                "purpose": "Long-running triage loop used to measure how fast a freeze lands",
                "criticality": "medium",
                "data_classification": "confidential",
            },
        )
        manifest = {
            "agent": AGENT,
            "version": version,
            "owner": "claims-platform",
            "tenant": TENANT,
            "purpose": "Long-running triage loop used to measure how fast a freeze lands",
            "model_policy": {
                "primary": "fake-small",
                "budget_usd_per_task": 5.0,
                "max_latency_p95_ms": 4000,
            },
            "tools": ["kb.search", "crm.lookup"],
            "data_scopes": ["claims:read", "kb:read"],
            "evals": {"suite": "triage", "min_success_rate": 0.9, "must_pass": []},
            "sla": {"availability": 99.5, "fallback": "queue-for-human"},
        }
        status, body = call(
            "POST",
            f"{base}/v1/agents/{TENANT}/{AGENT}/versions",
            PUB,
            {"manifest": manifest, "git_commit": "e2e"},
        )
        assert status in (201, 409), (status, body)
        status, body = call(
            "POST",
            f"{base}/v1/agents/{TENANT}/{AGENT}/versions/{version}:validate",
            PUB,
            {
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
            },
        )
        assert status == 200, (status, body)
        status, body = call(
            "POST",
            f"{base}/v1/agents/{TENANT}/{AGENT}/versions/{version}:promote",
            PUB,
            {"env": "prod"},
        )
        assert status == 200, (status, body)
        ok(f"{TENANT}/{AGENT}@{version} active in prod")

        # Önceki çalıştırma yarıda kaldıysa ajan dondurulmuş kalır: temiz başla.
        two_step_unfreeze(base)

        from docket import AgentFrozen, AgentRuntime
        from docket.signers import HmacSigner

        from docket_runner import (
            AgentRunner,
            FakeModel,
            ModelResponse,
            ToolRegistry,
            ToolSpec,
            Usage,
        )

        runtime = AgentRuntime(
            base_url=base,
            api_key="e2e-runtime",
            signing_key=SIGNING_KEY,
            grant_verifier=HmacSigner(SIGNING_KEY),
            tenant=TENANT,
            cache_dir=RUNNER_ROOT / ".e2e-cache",
            revocation_ttl_seconds=TTL_SECONDS,
        )
        tools = ToolRegistry(
            [
                ToolSpec(
                    name="kb.search",
                    handler=lambda args: {"hits": 1, "query": args.get("q")},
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
            [ModelResponse(text="still working", usage=Usage(10, 5))] * 2000,
            name="fake-small",
        )
        runner = AgentRunner(runtime=runtime, tools=tools, model=model)

        state: dict[str, float | int | str | None] = {
            "steps": 0,
            "aborted_at": None,
            "freeze_at": None,
            "error": None,
        }

        def long_run(ctx) -> str:
            while True:
                ctx.complete([{"role": "user", "content": "keep triaging"}])
                ctx.call_tool("crm.lookup", {"id": "CLM-42"})
                state["steps"] = int(state["steps"]) + 1
                time.sleep(STEP_SECONDS)

        def run_in_thread() -> None:
            try:
                runner.run(AGENT, long_run, env="prod")
            except AgentFrozen as exc:
                state["aborted_at"] = time.monotonic()
                state["error"] = exc.code
            except BaseException as exc:  # noqa: BLE001 — ölçüm betiği: her hata raporlanır
                state["aborted_at"] = time.monotonic()
                state["error"] = f"{type(exc).__name__}: {exc}"

        step(f"2. run starts (steps of {int(STEP_SECONDS * 1000)} ms, TTL {TTL_SECONDS} s)")
        worker = threading.Thread(target=run_in_thread, daemon=True)
        worker.start()
        deadline = time.monotonic() + 20
        while int(state["steps"]) < 3 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert int(state["steps"]) >= 3, f"run did not start: {state}"
        ok(f"run is working: {state['steps']} steps completed")

        step("3. operator freezes the agent (HTTP, security role)")
        status, body = call(
            "POST",
            f"{base}/v1/agents/{TENANT}/{AGENT}:freeze",
            SEC,
            {"reason": "prompt injection observed in production traffic"},
        )
        froze_at = time.monotonic()
        assert status == 200, (status, body)
        state["freeze_at"] = froze_at
        ok(f"frozen · cursor {body['cursor']} · reason recorded")

        status, refused = call("GET", f"{base}/v1/agents/{TENANT}/{AGENT}/resolve", RUN)
        assert status == 423, (status, refused)
        ok(f"resolve now {status} {refused.get('error')} · yeni koşu başlamaz")

        worker.join(timeout=30)
        assert state["aborted_at"] is not None, "the run never aborted"
        stop_ms = (float(state["aborted_at"]) - froze_at) * 1000
        steps_after = int(state["steps"])

        step("4. measured")
        detail(f"error_code {state['error']}")
        detail(f"freeze → abort: {stop_ms:.0f} ms (TTL {TTL_SECONDS * 1000:.0f} ms)")
        detail(f"steps completed before the abort: {steps_after}")
        assert state["error"] == "agent_frozen", state["error"]
        assert stop_ms <= TTL_SECONDS * 1000 + 500, f"stop took {stop_ms:.0f} ms"

        step("5. the abort is in the ledger, not just in the log")
        sql = (
            "SELECT a.outcome, a.error_code, v.semver FROM runtime_attestation a "
            "JOIN agent_version v ON v.id = a.version_id "
            "WHERE a.tenant = %s AND a.outcome = 'aborted' ORDER BY a.id DESC LIMIT 1"
        )
        script = (
            "import json,os,psycopg\n"
            "with psycopg.connect(os.environ['DATABASE_URL']) as c, c.cursor() as cur:\n"
            f"    cur.execute({sql!r}, ({TENANT!r},))\n"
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
        assert rows, "no aborted attestation"
        detail(f"attestation: outcome={rows[0][0]} error_code={rows[0][1]} v{rows[0][2]}")
        assert rows[0][1] == "agent_frozen"

        step("6. unfreeze: recovery is another event on the same cursor")
        status, body = two_step_unfreeze(base)
        assert status == 200, (status, body)
        status, _ = call("GET", f"{base}/v1/agents/{TENANT}/{AGENT}/resolve", RUN)
        ok(f"unfrozen (cursor {body['cursor']}) · resolve {status}")

        print(f"\nTime to stop: {stop_ms:.0f} ms after the freeze response.\n")
        return 0
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()


if __name__ == "__main__":
    raise SystemExit(main())
