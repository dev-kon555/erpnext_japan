# SPDX-License-Identifier: GPL-3.0-only
"""MCP サーバの組み立てと起動（stdio）。"""

from __future__ import annotations

import logging
import sys

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import __version__
from .audit import AuditLog
from .client import ERPNextClient, ERPNextConfig
from .registry import ToolSpec, select_tools, with_dry_run_and_audit
from .tools import build_tool_specs

log = logging.getLogger("erpnext_japan_mcp")


def build_server(client: ERPNextClient, specs: list[ToolSpec] | None = None, audit: AuditLog | None = None) -> MCPServer:
    """権限のあるツールだけを登録したサーバを返す。"""
    specs = specs if specs is not None else build_tool_specs(client)
    audit = audit or AuditLog()
    allowed, denied = select_tools(client, specs)
    server = MCPServer(name="erpnext-japan", version=__version__)
    for spec in allowed:
        fn = with_dry_run_and_audit(spec, audit, client.logged_user) if spec.writes else spec.fn
        server.add_tool(
            fn,
            name=spec.name,
            description=spec.description,
            annotations=ToolAnnotations(read_only_hint=spec.read_only_hint),
        )
    for spec in denied:
        log.info("権限が無いため公開しない: %s", spec.name)
    return server


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)  # stdout は MCP の通信に使う
    client = ERPNextClient(ERPNextConfig.from_env())
    build_server(client).run("stdio")


if __name__ == "__main__":
    main()
