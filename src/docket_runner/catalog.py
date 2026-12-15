"""Registry kataloğundan araç onayı okuma.

Onayın iki yeri var ve ikisi de gerekli:

- **registry** — onay kararı, denetim izi ve sahiplik burada. `PUT /v1/catalogs/tools/{name}`
  ile `schema_hash` + `required_scopes` yazılır.
- **mcp.lock.json** — çalışma anında okunan kopya. Runner'ın kimlik bilgisi (runtime rolü)
  katalogları okuyamaz; bu yüzden kilit, publisher/CI anahtarıyla üretilir ve Git'te taşınır.

Bu modül ikisini bağlar: canlı MCP şeması registry'nin onayladığı hash ile eşleşmezse kilit
yazılmaz. Böylece "onay" ile "çalışan şema" arasında sessiz bir boşluk kalmaz.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from typing import Any

from .errors import CatalogError, ToolDriftDetected
from .mcp import McpTool


def fetch_tool_catalog(
    base_url: str,
    api_key: str,
    *,
    tenant: str | None = None,
    timeout: float = 10.0,
) -> dict[str, dict[str, Any]]:
    """`GET /v1/catalogs/tools` — ad → kayıt. publisher ya da security rolü gerekir."""
    url = f"{base_url.rstrip('/')}/v1/catalogs/tools"
    if tenant:
        url += "?tenant=" + urllib.parse.quote(tenant, safe="")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "ignore")[:200]
        raise CatalogError(f"registry catalog {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CatalogError(f"registry unreachable: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CatalogError("registry catalog response is not JSON") from exc

    tools = payload.get("tools")
    if not isinstance(tools, list):
        raise CatalogError("registry catalog response has no 'tools' list")
    return {entry["name"]: entry for entry in tools if isinstance(entry, dict) and "name" in entry}


def report_observation(
    base_url: str,
    api_key: str,
    tool: str,
    schema_hash: str,
    *,
    server: str | None = None,
    fingerprint: str | None = None,
    tenant: str | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """`POST /v1/catalogs/tools/{tool}/observations` — okunan şemayı registry'ye bildirir.

    Bu bir *kanıt* gönderimidir, karar değil: registry onayla karşılaştırır, `drifted`
    döner ve drift'i audit olayı olarak yazar. Kararı yine `approvals_from_catalog`
    verir; gönderim başarısız olduğunda çağıran taraf uyarıp devam edebilir, çünkü
    kilit yazımını bir telemetri hatası durdurmamalı — ama sessizce de yutulmamalı.
    """
    path = urllib.parse.quote(tool, safe="")
    url = f"{base_url.rstrip('/')}/v1/catalogs/tools/{path}/observations"
    if tenant:
        url += "?tenant=" + urllib.parse.quote(tenant, safe="")
    body: dict[str, Any] = {"schema_hash": schema_hash}
    if server:
        body["server"] = server
    if fingerprint:
        body["fingerprint"] = fingerprint
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "ignore")[:200]
        raise CatalogError(f"registry observation {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CatalogError(f"registry unreachable: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CatalogError("registry observation response is not JSON") from exc

    if not isinstance(payload, dict):
        raise CatalogError("registry observation response is not an object")
    return payload


def approvals_from_catalog(
    live: Sequence[McpTool],
    catalog: Mapping[str, dict[str, Any]],
    *,
    allow_unapproved: bool = False,
) -> dict[str, list[str]]:
    """Canlı araçları registry onayıyla karşılaştırır; onaylı kapsamları döndürür.

    Onaysız araç varsa `CatalogError`, şema uyuşmazlığı varsa `ToolDriftDetected`.
    `allow_unapproved` yalnız yerel denemeler içindir; kilit dosyasına yazılan bir
    araç yine de şemasıyla sabitlenir.
    """
    scopes: dict[str, list[str]] = {}
    for tool in live:
        entry = catalog.get(tool.name)
        approved_hash = (entry or {}).get("schema_hash")
        if not entry or not approved_hash:
            if not allow_unapproved:
                raise CatalogError(
                    f"tool {tool.name!r} has no approved schema in the registry catalog "
                    "(PUT schema_hash, or pass --allow-unapproved for a local trial)"
                )
            scopes[tool.name] = list((entry or {}).get("required_scopes") or [])
            continue
        if approved_hash != tool.schema_hash:
            raise ToolDriftDetected(
                f"registry approves {tool.name} at {approved_hash[:19]}… but the live server "
                f"serves {tool.schema_hash[:19]}…"
            )
        scopes[tool.name] = list(entry.get("required_scopes") or [])
    return scopes
