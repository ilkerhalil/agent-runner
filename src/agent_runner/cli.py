"""Komut satırı: MCP kilidini üret ve doğrula.

Kilit dosyası CI'da üretilir, PR'da incelenir, çalışma anında zorlanır. Bu yüzden
`mcp lock` ile `mcp verify` aynı kod yolunu kullanır — ikisi farklı davranırsa
onayın bir anlamı kalmaz.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .errors import RunnerError
from .mcp import HttpTransport, McpLock, McpSession, StdioTransport, verify_lock


def _session(args: argparse.Namespace) -> McpSession:
    if args.url:
        transport: StdioTransport | HttpTransport = HttpTransport(args.url)
    elif args.command:
        transport = StdioTransport(args.command.split())
    else:
        raise SystemExit("either --command or --url is required")
    return McpSession(transport)


def _scopes(values: list[str] | None) -> dict[str, list[str]]:
    scopes: dict[str, list[str]] = {}
    for item in values or []:
        tool, _, scope_list = item.partition("=")
        if not _:
            raise SystemExit(f"scope must be tool=scope1,scope2: {item}")
        scopes[tool] = [scope.strip() for scope in scope_list.split(",") if scope.strip()]
    return scopes


def cmd_mcp_lock(args: argparse.Namespace) -> int:
    session = _session(args)
    try:
        session.initialize()
        tools = session.list_tools()
        lock = McpLock.from_tools(
            server=args.server,
            fingerprint=session.fingerprint,
            tools=tools,
            scopes=_scopes(args.scope),
        )
    finally:
        session.close()

    path = Path(args.out)
    if path.exists() and not args.replace:
        lock = McpLock.load(path).merge(lock)
    lock.write(path)
    print(f"approved {len(tools)} tool(s) from {args.server} → {path}")
    for tool in sorted(tools, key=lambda item: item.name):
        print(f"  · {tool.name} {tool.schema_hash[:19]}…")
    return 0


def cmd_mcp_verify(args: argparse.Namespace) -> int:
    lock = McpLock.load(args.lock)
    session = _session(args)
    try:
        session.initialize()
        live = session.list_tools()
        verify_lock(lock, server=args.server, live=live, fingerprint=session.fingerprint)
    except RunnerError as exc:
        print(f"[FAIL] {getattr(exc, 'code', 'error')}: {exc}", file=sys.stderr)
        return 1
    finally:
        session.close()
    print(f"[PASS] {args.server}: {len(live)} tool(s) match the approved lock")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-runner",
        description="Run agents under a signed manifest; approve MCP tool schemas.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    lock = sub.add_parser("mcp-lock", help="approve the live MCP tool schemas into a lock file")
    lock.add_argument("--server", required=True)
    lock.add_argument("--command", help="stdio server command, e.g. 'python server.py'")
    lock.add_argument("--url", help="HTTP MCP endpoint")
    lock.add_argument("--out", default="mcp.lock.json")
    lock.add_argument("--replace", action="store_true", help="drop other servers from the lock")
    lock.add_argument(
        "--scope",
        action="append",
        metavar="TOOL=SCOPE[,SCOPE]",
        help="scope a tool needs from the grant (repeatable)",
    )
    lock.set_defaults(func=cmd_mcp_lock)

    verify = sub.add_parser("mcp-verify", help="fail if the live server drifted from the lock")
    verify.add_argument("--server", required=True)
    verify.add_argument("--command")
    verify.add_argument("--url")
    verify.add_argument("--lock", default="mcp.lock.json")
    verify.set_defaults(func=cmd_mcp_verify)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not hasattr(args, "func"):
        print(json.dumps({"error": "no command"}), file=sys.stderr)
        return 2
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
