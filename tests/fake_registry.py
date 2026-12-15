"""Sahte registry: gerçek HTTP, gerçek imza, veritabanı yok.

Runner'ı SQL'e bağlamadan uçtan uca sınamanın yolu, registry'nin *sözleşmesini*
taklit etmek: aynı `build_signed_payload`, aynı HMAC imzası, aynı grant biçimi,
aynı 401/404 davranışı. Fark yalnızca arkasında Postgres olmaması.
"""

from __future__ import annotations

import json
import threading
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from docket.grants import issue_grant
from docket.manifest import AgentManifest
from docket.payload import build_signed_payload
from docket.signers import HmacSigner

TENANT = "acme"
SIGNING_KEY = "test-signing-key-with-enough-entropy"
GRANT_KEY = "test-grant-key-with-enough-entropy"


def make_manifest(**overrides: Any) -> AgentManifest:
    base: dict[str, Any] = {
        "agent": "claim-triage",
        "version": "2.3.1",
        "owner": "claims-platform",
        "tenant": TENANT,
        "purpose": "Triage incoming insurance claims and route them to the right desk.",
        "model_policy": {
            "primary": "fake-small",
            "escalate_to": None,
            "budget_usd_per_task": 0.05,
            "max_latency_p95_ms": 4000,
        },
        "tools": ["kb.search", "crm.lookup"],
        "data_scopes": ["claims:read", "kb:read"],
        "evals": {"suite": "triage", "min_success_rate": 0.9, "must_pass": ["routing"]},
        "human_gate": None,
        "sla": {"availability": 99.5, "fallback": "queue-for-human"},
    }
    base.update(overrides)
    return AgentManifest.model_validate(base)


@dataclass
class FakeRegistry:
    """Registry sözleşmesini konuşan, bellekte yaşayan sahte sunucu."""

    manifest: AgentManifest = field(default_factory=make_manifest)
    env: str = "prod"
    region: str = "default"
    grant_ttl_s: int = 60
    manifest_ttl_s: int = 300
    signer: HmacSigner = field(default_factory=lambda: HmacSigner(SIGNING_KEY))
    grant_signer_key: str = GRANT_KEY
    down: bool = False
    unauthorized: bool = False
    attestations: list[dict[str, Any]] = field(default_factory=list)
    catalog_tools: list[dict[str, Any]] = field(default_factory=list)
    catalog_requests: list[str] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    fail_observations: bool = False
    revocations: list[dict[str, Any]] = field(default_factory=list)
    revocation_requests: list[str] = field(default_factory=list)
    _server: ThreadingHTTPServer | None = None
    _thread: threading.Thread | None = None

    # -- zarf ---------------------------------------------------------------

    def envelope(
        self, *, manifest_ttl_s: int | None = None, grant_ttl_s: int | None = None
    ) -> dict:
        manifest = self.manifest
        expires = datetime.now(UTC) + timedelta(seconds=manifest_ttl_s or self.manifest_ttl_s)
        expires_at = expires.isoformat()
        signed = build_signed_payload(
            agent=manifest.agent,
            tenant=manifest.tenant,
            version=manifest.version,
            env=self.env,
            manifest_hash=manifest.sha256(),
            expires_at=expires_at,
            region=self.region,
        )
        grant = issue_grant(
            signer=HmacSigner(self.grant_signer_key),
            agent=manifest.agent,
            tenant=manifest.tenant,
            version=manifest.version,
            env=self.env,
            scopes=list(manifest.data_scopes),
            audience=list(manifest.tools),
            expires_at=datetime.now(UTC) + timedelta(seconds=grant_ttl_s or self.grant_ttl_s),
        )
        return {
            "agent": manifest.agent,
            "tenant": manifest.tenant,
            "version": manifest.version,
            "env": self.env,
            "region": self.region,
            "manifest": manifest.model_dump(mode="json", exclude_none=True),
            "manifest_hash": manifest.sha256(),
            "signature": self.signer.sign(signed),
            "expires_at": expires_at,
            "grant": grant,
        }

    # -- HTTP ---------------------------------------------------------------

    @property
    def base_url(self) -> str:
        assert self._server is not None, "registry not started"
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> FakeRegistry:
        registry = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:  # sessiz test çıktısı
                pass

            def _reply(self, status: int, body: dict) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
                if registry.down:
                    self._reply(503, {"detail": "registry is down"})
                    return
                if registry.unauthorized:
                    self._reply(401, {"detail": "invalid api key"})
                    return
                if "/resolve" in self.path:
                    self._reply(200, registry.envelope())
                    return
                if "/v1/revocations" in self.path:
                    registry.revocation_requests.append(self.path)
                    self._reply(
                        200,
                        {"cursor": len(registry.revocations), "changes": registry.revocations},
                    )
                    return
                if "/v1/catalogs/tools" in self.path:
                    registry.catalog_requests.append(self.path)
                    self._reply(200, {"tools": registry.catalog_tools})
                    return
                self._reply(404, {"detail": "not found"})

            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if registry.down:
                    self._reply(503, {"detail": "registry is down"})
                    return
                if "/observations" in self.path:
                    if registry.fail_observations:
                        self._reply(503, {"error": "unavailable", "message": "try later"})
                        return
                    tool = self.path.split("/v1/catalogs/tools/", 1)[-1].split("/")[0]
                    tool = urllib.parse.unquote(tool)
                    approved = {t.get("name"): t.get("schema_hash") for t in registry.catalog_tools}
                    if tool not in approved:
                        self._reply(404, {"error": "tool_not_found", "message": tool})
                        return
                    registry.observations.append({"tool": tool, **body, "path": self.path})
                    hash_seen = body.get("schema_hash")
                    drifted = bool(approved[tool]) and approved[tool] != hash_seen
                    self._reply(
                        201,
                        {
                            "tool": tool,
                            "approved_hash": approved[tool],
                            "observed_hash": hash_seen,
                            "drifted": drifted,
                        },
                    )
                    return
                if "/attest" in self.path:
                    registry.attestations.append(body)
                    self._reply(200, {"ok": True, **body})
                    return
                self._reply(404, {"detail": "not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return registry

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
