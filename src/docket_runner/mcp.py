"""MCP araç geçidi: onaylanan şema ile canlı şema aynı mı?

Registry bir aracın *adını* onaylar. MCP dünyasında ad sabit kalırken şema
değişebilir: aynı `search` aracı bir güncellemeyle `tenant` parametresini
kaldırıp `all_tenants` ekleyebilir. Ajan hâlâ onaylı manifestle çalışır, ama
artık başka bir aracı çağırıyordur. Buna rug-pull denir ve kapıda görünmez.

Bu modül üç şeyi yapar:

1. MCP sunucusuyla konuşur (`initialize` → `tools/list` → `tools/call`), stdio
   ya da HTTP JSON-RPC üzerinden.
2. Her aracın şemasını kanonik JSON üzerinden hash'ler.
3. Kilit dosyasındaki (`mcp.lock.json`) onaylı hash ile canlı hash'i karşılaştırır;
   uyuşmazsa **hiçbir araç çalışmaz** — `ToolDriftDetected`.

Kilit dosyası Git'te yaşar ve PR'da görünür: onay, kod incelemesiyle verilir.
Registry'nin `tool_catalog` tablosu sahibi ve açıklamayı tutar; şema onayı oraya
taşındığında burası da oradan okur.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any, Protocol

from .errors import McpError, ToolDriftDetected
from .tools import ToolRegistry, ToolSpec

PROTOCOL_VERSION = "2025-06-18"
LOCK_VERSION = 1


# -- taşıma katmanı ----------------------------------------------------------


class Transport(Protocol):
    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]: ...

    def close(self) -> None: ...

    @property
    def fingerprint(self) -> str: ...


def _rpc_error(payload: dict[str, Any]) -> McpError:
    error = payload.get("error") or {}
    return McpError(f"MCP error {error.get('code')}: {error.get('message')}")


class StdioTransport:
    """Yerel MCP sunucusu: satır bazlı JSON-RPC, tek süreç."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        env: dict[str, str] | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.command = list(command)
        self.timeout = timeout
        self._id = 0
        self._proc = subprocess.Popen(  # noqa: S603 - komut çağıran tarafından verilir
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
            env={**os.environ, **(env or {})},
        )

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._proc.stdin is None or self._proc.stdout is None:
            raise McpError("MCP process has no pipes")
        self._id += 1
        message = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        self._proc.stdin.write(json.dumps(message) + "\n")
        self._proc.stdin.flush()

        while True:
            ready, _, _ = select.select([self._proc.stdout], [], [], self.timeout)
            if not ready:
                raise McpError(f"MCP server timed out on {method}")
            line = self._proc.stdout.readline()
            if not line:
                raise McpError(f"MCP server closed the pipe during {method}")
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue  # sunucu log satırı yazmış olabilir
            if payload.get("id") != self._id:
                continue  # bildirim (notification) ya da eski yanıt
            if "error" in payload:
                raise _rpc_error(payload)
            result = payload.get("result")
            if not isinstance(result, dict):
                raise McpError(f"MCP server returned no result for {method}")
            return result

    def close(self) -> None:
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:  # pragma: no cover - sert kapanış
                self._proc.kill()

    @property
    def fingerprint(self) -> str:
        return "stdio:" + " ".join(self.command)


class HttpTransport:
    """Uzak MCP sunucusu: JSON-RPC 2.0 POST (durumsuz, tek yanıt)."""

    def __init__(
        self, url: str, *, headers: dict[str, str] | None = None, timeout: float = 20.0
    ) -> None:
        self.url = url
        self.headers = headers or {}
        self.timeout = timeout
        self._id = 0

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        body = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                **self.headers,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise McpError(f"MCP server {exc.code} on {method}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise McpError(f"MCP server unreachable: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise McpError("MCP response is not JSON") from exc
        if "error" in payload:
            raise _rpc_error(payload)
        result = payload.get("result")
        if not isinstance(result, dict):
            raise McpError(f"MCP server returned no result for {method}")
        return result

    def close(self) -> None:  # durumsuz: kapatılacak bir şey yok
        return None

    @property
    def fingerprint(self) -> str:
        return "http:" + self.url


# -- araç ve oturum ----------------------------------------------------------


def canonical_schema(name: str, description: str, input_schema: dict[str, Any]) -> str:
    """Şema hash'i anahtar sırasından bağımsız olmalı; aksi hâlde her serde drift olur."""
    payload = {"name": name, "description": description, "inputSchema": input_schema}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True)
class McpTool:
    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> McpTool:
        return cls(
            name=payload.get("name", ""),
            description=payload.get("description") or "",
            input_schema=payload.get("inputSchema") or {},
        )

    @property
    def schema_hash(self) -> str:
        body = canonical_schema(self.name, self.description, self.input_schema)
        return "sha256:" + sha256(body.encode("utf-8")).hexdigest()


class McpSession:
    """İstemci tarafı MCP oturumu: el sıkışma, araç listesi, araç çağrısı."""

    def __init__(
        self,
        transport: Transport,
        *,
        client_name: str = "docket-runner",
        client_version: str = "0.1.0",
    ) -> None:
        self.transport = transport
        self.client_name = client_name
        self.client_version = client_version
        self._initialized = False

    @property
    def fingerprint(self) -> str:
        return self.transport.fingerprint

    def initialize(self) -> dict[str, Any]:
        result = self.transport.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": self.client_name, "version": self.client_version},
            },
        )
        self._initialized = True
        return result

    def list_tools(self) -> list[McpTool]:
        self._require_initialized()
        result = self.transport.request("tools/list", {})
        return [McpTool.from_payload(item) for item in result.get("tools") or []]

    def call_tool(self, name: str, args: dict[str, Any]) -> Any:
        self._require_initialized()
        result = self.transport.request("tools/call", {"name": name, "arguments": args})
        if result.get("isError"):
            raise McpError(f"MCP tool {name!r} reported an error: {result.get('content')}")
        if "structuredContent" in result:
            return result["structuredContent"]
        parts = [part.get("text", "") for part in result.get("content") or []]
        return "\n".join(part for part in parts if part)

    def close(self) -> None:
        self.transport.close()

    def _require_initialized(self) -> None:
        if not self._initialized:
            raise McpError("MCP session used before initialize()")


# -- kilit dosyası -----------------------------------------------------------


@dataclass(frozen=True)
class ToolApproval:
    schema_hash: str
    required_scopes: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {"schema_hash": self.schema_hash, "required_scopes": list(self.required_scopes)}


@dataclass
class McpLock:
    """Git'te yaşayan onay listesi: sunucu → araç → şema hash'i + kapsamlar."""

    servers: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def from_tools(
        cls,
        *,
        server: str,
        fingerprint: str,
        tools: Iterable[McpTool],
        scopes: Mapping[str, Sequence[str]] | None = None,
    ) -> McpLock:
        scopes = scopes or {}
        return cls(
            servers={
                server: {
                    "transport": fingerprint,
                    "tools": {
                        tool.name: ToolApproval(
                            schema_hash=tool.schema_hash,
                            required_scopes=tuple(scopes.get(tool.name, ())),
                        ).to_json()
                        for tool in tools
                    },
                }
            }
        )

    def merge(self, other: McpLock) -> McpLock:
        servers = {name: dict(entry) for name, entry in self.servers.items()}
        servers.update(other.servers)
        return McpLock(servers=servers)

    def to_json(self) -> dict[str, Any]:
        return {"version": LOCK_VERSION, "servers": self.servers}

    def approvals(self, server: str) -> dict[str, ToolApproval]:
        entry = self.servers.get(server) or {}
        return {
            name: ToolApproval(
                schema_hash=value["schema_hash"],
                required_scopes=tuple(value.get("required_scopes") or ()),
            )
            for name, value in (entry.get("tools") or {}).items()
        }

    def fingerprint(self, server: str) -> str | None:
        entry = self.servers.get(server) or {}
        return entry.get("transport")

    @classmethod
    def load(cls, path: str | Path) -> McpLock:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data.get("version") != LOCK_VERSION:
            raise McpError(f"unsupported lock version: {data.get('version')}")
        return cls(servers=data.get("servers") or {})

    def write(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps(self.to_json(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )


def verify_lock(lock: McpLock, *, server: str, live: Sequence[McpTool], fingerprint: str) -> None:
    """Onaylı şema ile canlı şema aynı değilse hiçbir araç çalışmaz."""
    approved_fingerprint = lock.fingerprint(server)
    if approved_fingerprint is None:
        raise ToolDriftDetected(f"MCP server {server!r} has no approved lock entry")
    if approved_fingerprint != fingerprint:
        raise ToolDriftDetected(
            f"MCP server {server!r} transport changed: {approved_fingerprint} -> {fingerprint}"
        )

    approved = lock.approvals(server)
    live_by_name = {tool.name: tool for tool in live}

    removed = sorted(set(approved) - set(live_by_name))
    if removed:
        raise ToolDriftDetected(f"MCP server {server!r} removed approved tools: {removed}")

    for name, approval in sorted(approved.items()):
        actual = live_by_name[name].schema_hash
        if actual != approval.schema_hash:
            raise ToolDriftDetected(
                f"MCP tool {server}/{name} drifted: approved {approval.schema_hash[:19]}… "
                f"but live schema hashes to {actual[:19]}…"
            )


# -- geçit -------------------------------------------------------------------


class McpGateway:
    """Onaylı kilit + canlı sunucu → araç kayıt defteri.

    `connect` başarısız olursa (drift, eksik onay) hiçbir ToolSpec üretilmez;
    runner o ajanı başlatamaz.
    """

    def __init__(self, *, server: str, session: McpSession, lock: McpLock) -> None:
        self.server = server
        self.session = session
        self.lock = lock
        self._registry: ToolRegistry | None = None
        self.tools: list[McpTool] = []

    @classmethod
    def connect(cls, *, server: str, session: McpSession, lock: McpLock) -> McpGateway:
        gateway = cls(server=server, session=session, lock=lock)
        session.initialize()
        live = session.list_tools()
        verify_lock(lock, server=server, live=live, fingerprint=session.fingerprint)
        gateway.tools = live
        return gateway

    def registry(self) -> ToolRegistry:
        """Kilitteki kapsamlarla, çağrıları MCP sunucusuna ileten kayıt defteri."""
        if self._registry is not None:
            return self._registry
        approvals = self.lock.approvals(self.server)
        specs = [
            ToolSpec(
                name=tool.name,
                handler=self._handler(tool.name),
                required_scopes=approvals[tool.name].required_scopes,
                description=tool.description,
                parameters=tool.input_schema,
            )
            for tool in self.tools
            if tool.name in approvals
        ]
        self._registry = ToolRegistry(specs)
        return self._registry

    def _handler(self, name: str) -> Callable[[dict[str, Any]], Any]:
        def call(args: dict[str, Any]) -> Any:
            return self.session.call_tool(name, args)

        return call

    def close(self) -> None:
        self.session.close()
