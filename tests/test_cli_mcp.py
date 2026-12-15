"""CLI: kilit üretimi ve drift denetimi — CI'nın çalıştırdığı yol."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from docket_runner.cli import main
from docket_runner.mcp import McpLock
from tests.fake_registry import FakeRegistry
from tests.test_mcp import session

SERVER = Path(__file__).resolve().parent / "mcp_server.py"


@pytest.fixture
def lock_file(tmp_path: Path) -> Path:
    return tmp_path / "mcp.lock.json"


def command() -> str:
    return f"{sys.executable} {SERVER}"


def test_mcp_lock_then_verify(lock_file: Path) -> None:
    exit_code = main(
        [
            "mcp-lock",
            "--server",
            "kb",
            "--command",
            command(),
            "--out",
            str(lock_file),
            "--scope",
            "kb.search=kb:read",
            "--scope",
            "crm.lookup=claims:read",
        ]
    )
    assert exit_code == 0

    data = json.loads(lock_file.read_text())
    assert set(data["servers"]["kb"]["tools"]) == {"kb.search", "crm.lookup"}
    assert data["servers"]["kb"]["tools"]["kb.search"]["required_scopes"] == ["kb:read"]

    assert (
        main(["mcp-verify", "--server", "kb", "--command", command(), "--lock", str(lock_file)])
        == 0
    )


def test_verify_fails_when_the_server_drifts(lock_file: Path, monkeypatch: Any) -> None:
    assert (
        main(["mcp-lock", "--server", "kb", "--command", command(), "--out", str(lock_file)]) == 0
    )

    monkeypatch.setenv("FAKE_MCP_DRIFT", "1")
    exit_code = main(
        ["mcp-verify", "--server", "kb", "--command", command(), "--lock", str(lock_file)]
    )
    assert exit_code == 1


def test_lock_merges_servers_unless_replace_is_given(lock_file: Path) -> None:
    base = McpLock.load  # dokunmadan bırak: dosya CLI ile üretilsin
    assert base is not None
    main(["mcp-lock", "--server", "kb", "--command", command(), "--out", str(lock_file)])
    main(["mcp-lock", "--server", "other", "--command", command(), "--out", str(lock_file)])
    assert set(McpLock.load(lock_file).servers) == {"kb", "other"}

    main(
        [
            "mcp-lock",
            "--server",
            "kb",
            "--command",
            command(),
            "--out",
            str(lock_file),
            "--replace",
        ]
    )
    assert set(McpLock.load(lock_file).servers) == {"kb"}


def test_scope_argument_requires_an_equals_sign(lock_file: Path) -> None:
    from docket_runner.cli import _scopes

    with pytest.raises(SystemExit):
        _scopes(["kb.search"])


# -- registry onayı ----------------------------------------------------------


def _live_tools() -> list[dict[str, Any]]:
    probe = session()
    try:
        probe.initialize()
        return [
            {
                "name": tool.name,
                "schema_hash": tool.schema_hash,
                "required_scopes": ["kb:read"] if tool.name == "kb.search" else ["claims:read"],
            }
            for tool in probe.list_tools()
        ]
    finally:
        probe.close()


def _lock_with_registry(
    registry_server: Any, lock_file: Path, *extra: str, monkeypatch: Any
) -> int:
    monkeypatch.setenv("REGISTRY_API_KEY", "publisher-key")
    return main(
        [
            "mcp-lock",
            "--server",
            "kb",
            "--command",
            command(),
            "--out",
            str(lock_file),
            "--registry",
            registry_server.base_url,
            *extra,
        ]
    )


def test_lock_uses_the_registry_approval(lock_file: Path, monkeypatch: Any) -> None:
    server = FakeRegistry(catalog_tools=_live_tools()).start()
    try:
        assert _lock_with_registry(server, lock_file, monkeypatch=monkeypatch) == 0
    finally:
        server.stop()

    lock = McpLock.load(lock_file)
    assert lock.approvals("kb")["kb.search"].required_scopes == ("kb:read",)
    assert lock.approvals("kb")["crm.lookup"].required_scopes == ("claims:read",)


def test_lock_refuses_a_schema_the_registry_did_not_approve(
    lock_file: Path, monkeypatch: Any
) -> None:
    tools = _live_tools()
    tools[0] = dict(tools[0], schema_hash="sha256:" + "b" * 64)
    server = FakeRegistry(catalog_tools=tools).start()
    try:
        assert _lock_with_registry(server, lock_file, monkeypatch=monkeypatch) == 1
    finally:
        server.stop()
    assert not lock_file.exists()


def test_lock_refuses_a_tool_without_any_approval(lock_file: Path, monkeypatch: Any) -> None:
    tools = [tool for tool in _live_tools() if tool["name"] == "kb.search"]
    server = FakeRegistry(catalog_tools=tools).start()
    try:
        assert _lock_with_registry(server, lock_file, monkeypatch=monkeypatch) == 1
        # Yerel deneme için açık izin varsa kilit yazılır ama şema yine sabitlenir.
        assert (
            _lock_with_registry(server, lock_file, "--allow-unapproved", monkeypatch=monkeypatch)
            == 0
        )
    finally:
        server.stop()

    assert "crm.lookup" in McpLock.load(lock_file).approvals("kb")


def test_lock_fails_when_the_registry_is_unreachable(lock_file: Path, monkeypatch: Any) -> None:
    server = FakeRegistry(catalog_tools=_live_tools()).start()
    server.down = True
    try:
        assert _lock_with_registry(server, lock_file, monkeypatch=monkeypatch) == 1
    finally:
        server.stop()


def test_catalog_tenant_is_passed_through(lock_file: Path, monkeypatch: Any) -> None:
    server = FakeRegistry(catalog_tools=_live_tools()).start()
    try:
        assert (
            _lock_with_registry(
                server, lock_file, "--catalog-tenant", "acme", monkeypatch=monkeypatch
            )
            == 0
        )
        assert server.catalog_requests and "tenant=acme" in server.catalog_requests[0]
    finally:
        server.stop()


# -- schema observations -----------------------------------------------------


def test_lock_reports_every_live_schema_to_the_registry(lock_file: Path, monkeypatch: Any) -> None:
    """Kilit yazılırken registry'ye *kanıt* da gider: ne görüldü, hangi sunucudan."""
    server = FakeRegistry(catalog_tools=_live_tools()).start()
    try:
        assert _lock_with_registry(server, lock_file, monkeypatch=monkeypatch) == 0
    finally:
        server.stop()

    reported = {item["tool"]: item for item in server.observations}
    assert set(reported) == {"kb.search", "crm.lookup"}
    assert reported["kb.search"]["server"] == "kb"
    assert reported["kb.search"]["schema_hash"].startswith("sha256:")
    assert reported["kb.search"]["fingerprint"].startswith("stdio:")


def test_a_drifted_schema_is_reported_before_the_lock_is_refused(
    lock_file: Path, monkeypatch: Any
) -> None:
    """Drift kilit yazımını düşürür; registry yine de ne görüldüğünü bilmeli."""
    tools = _live_tools()
    tools[0] = dict(tools[0], schema_hash="sha256:" + "b" * 64)
    server = FakeRegistry(catalog_tools=tools).start()
    try:
        assert _lock_with_registry(server, lock_file, monkeypatch=monkeypatch) == 1
    finally:
        server.stop()

    assert not lock_file.exists()
    reported = {item["tool"]: item for item in server.observations}
    assert reported["kb.search"]["schema_hash"] != tools[0]["schema_hash"]


def test_no_report_leaves_the_registry_without_observations(
    lock_file: Path, monkeypatch: Any
) -> None:
    """Çevrimdışı koşu: onay okunur, gözlem gönderilmez."""
    server = FakeRegistry(catalog_tools=_live_tools()).start()
    try:
        code = _lock_with_registry(server, lock_file, "--no-report", monkeypatch=monkeypatch)
    finally:
        server.stop()

    assert code == 0
    assert server.observations == []


def test_a_failed_report_warns_but_still_writes_the_lock(
    lock_file: Path, monkeypatch: Any, capsys: Any
) -> None:
    """Gözlem telemetridir: kaybolursa kilit yine yazılır — ama sessizce değil."""
    server = FakeRegistry(catalog_tools=_live_tools()).start()
    server.fail_observations = True
    try:
        code = _lock_with_registry(server, lock_file, monkeypatch=monkeypatch)
    finally:
        server.stop()

    assert code == 0
    assert lock_file.exists()
    assert "[WARN] observation" in capsys.readouterr().err


def test_the_module_entry_point_runs_the_same_cli(tmp_path: Path) -> None:
    """`python -m docket_runner` — konteynerde PATH'te betik olmayabilir."""
    import subprocess

    result = subprocess.run(
        [sys.executable, "-m", "docket_runner", "mcp-lock", "--help"],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0
    assert "usage: docket-runner mcp-lock" in result.stdout
    assert "--no-report" in result.stdout
